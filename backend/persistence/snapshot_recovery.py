"""Gate 2.2.6 — recover shared physical stone state from published snapshots.

Recovery reconstructs privately (storage + DENTSNP1 + event replay), then
installs into ``StoneCache`` only after tip recheck. Expensive work never holds
``transition_lock``. PostgreSQL row lock ordering matches the strike path:
``SELECT … FOR UPDATE`` before ``transition_lock``.

``last_snapshot_*`` is the publication pointer and is never moved by recovery.
``last_verified_*`` is the physical-fingerprint watermark and may advance
monotonically to the recovered tip after successful installation.

A permanently invalid snapshot artifact does not quarantine the stone.
Authoritative history integrity failures may quarantine under existing policy.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import psycopg
from psycopg.rows import dict_row

from physics.asset import LoadedStoneAsset
from physics.state import StoneState

from .contracts import PHYSICS_ENGINE_VERSION
from .object_storage import ObjectNotFoundError, ObjectStorage, ObjectStorageFailureError
from .reconstruction import (
    ReconstructionError,
    hardness_lut_sha256,
    reconstruct_to_seq,
    replay_events_after,
)
from .snapshot_publish import (
    SnapshotArtifactError,
    SnapshotByteIntegrityError,
    SnapshotIdentityMismatchError,
    SnapshotMetadataMismatchError,
    SnapshotObjectMissingError,
    SnapshotStorageTransientError,
    SnapshotVerificationError,
    VerifiedSnapshotArtifact,
    verify_stored_snapshot,
)
from .stone_service import StoneCache


class RecoverySource(str, Enum):
    SNAPSHOT = "snapshot"
    GENESIS = "genesis"


class RecoveryOutcome(str, Enum):
    SUCCESS_SNAPSHOT = "success_snapshot"
    SUCCESS_FALLBACK_SNAPSHOT = "success_fallback_snapshot"
    SUCCESS_GENESIS = "success_genesis"
    NO_PUBLISHED_SNAPSHOT = "no_published_snapshot"
    SNAPSHOT_OBJECT_MISSING = "snapshot_object_missing"
    TRANSIENT_STORAGE_FAILURE = "transient_storage_failure"
    SNAPSHOT_BYTE_INTEGRITY_FAILURE = "snapshot_byte_integrity_failure"
    SNAPSHOT_SEMANTIC_FAILURE = "snapshot_semantic_failure"
    SNAPSHOT_IDENTITY_MISMATCH = "snapshot_identity_mismatch"
    HISTORICAL_METADATA_MISMATCH = "historical_metadata_mismatch"
    EVENT_REPLAY_FAILURE = "event_replay_failure"
    AUTHORITATIVE_EVENT_CHAIN_FAILURE = "authoritative_event_chain_failure"
    DATABASE_FAILURE = "database_failure"
    POINTER_INCONSISTENCY = "pointer_inconsistency"
    TIP_MISMATCH = "tip_mismatch"
    CACHE_REGRESSION_BLOCKED = "cache_regression_blocked"
    FAILED_CLOSED = "failed_closed"


class RecoveryError(Exception):
    """Base class for Gate 2.2.6 recovery failures."""


class RecoveryHistoryIntegrityError(RecoveryError):
    """Authoritative PostgreSQL history / tip metadata is inconsistent."""


class RecoveryDatabaseError(RecoveryError):
    """PostgreSQL connectivity or transaction failure."""


class RecoveryProcessInterrupt(RecoveryError):
    """Test-only simulated process interruption during private reconstruct/replay."""


@dataclass(frozen=True, slots=True)
class SnapshotCandidate:
    snapshot_id: uuid.UUID
    stone_id: uuid.UUID
    seq: int
    state_version: int
    object_key: str
    payload_sha256: str
    physical_fingerprint: str
    event_chain_digest: str
    asset_binary_sha256: str
    hardness_lut_sha256: str
    engine_version: str


@dataclass(frozen=True, slots=True)
class CandidateAttempt:
    seq: int
    snapshot_id: uuid.UUID | None
    object_key: str | None
    permanent_failure: bool
    outcome: RecoveryOutcome
    detail: str


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    stone_id: uuid.UUID
    outcome: RecoveryOutcome
    success: bool
    original_tip_seq: int
    original_tip_state_version: int
    recovered_seq: int | None
    recovered_state_version: int | None
    recovery_source: RecoverySource | None
    snapshot_seq: int | None
    snapshot_id: uuid.UUID | None
    snapshot_object_key: str | None
    events_replayed: int
    life_spent: int | None
    life_remaining: int | None
    consumed_ordinary: int | None
    terminal_disposal: int | None
    mass_dfix: int | None
    occupied_count: int | None
    iso_count: int | None
    completed: bool | None
    physical_fingerprint: str | None
    event_chain_digest: str | None
    fallback_required: bool
    watermark_advanced: bool
    cache_installed: bool
    detail: str
    attempts: tuple[CandidateAttempt, ...] = ()
    transient_failures: tuple[str, ...] = ()


@dataclass
class _PrivateReconstruction:
    state: StoneState
    tip_event_chain_digest: str
    tip_physical_fingerprint: str
    baseline_seq: int
    events_replayed: int
    source: RecoverySource
    snapshot_id: uuid.UUID | None
    snapshot_seq: int | None
    snapshot_object_key: str | None
    artifact: VerifiedSnapshotArtifact | None
    fallback_required: bool


def _classify_snapshot_error(exc: BaseException) -> tuple[RecoveryOutcome, bool]:
    """Map verification errors → outcome + whether failure is permanent."""
    if isinstance(exc, SnapshotStorageTransientError):
        return RecoveryOutcome.TRANSIENT_STORAGE_FAILURE, False
    if isinstance(exc, SnapshotObjectMissingError):
        return RecoveryOutcome.SNAPSHOT_OBJECT_MISSING, True
    if isinstance(exc, SnapshotByteIntegrityError):
        return RecoveryOutcome.SNAPSHOT_BYTE_INTEGRITY_FAILURE, True
    if isinstance(exc, SnapshotIdentityMismatchError):
        return RecoveryOutcome.SNAPSHOT_IDENTITY_MISMATCH, True
    if isinstance(exc, SnapshotMetadataMismatchError):
        return RecoveryOutcome.HISTORICAL_METADATA_MISMATCH, True
    if isinstance(exc, SnapshotArtifactError):
        return RecoveryOutcome.SNAPSHOT_SEMANTIC_FAILURE, True
    if isinstance(exc, SnapshotVerificationError):
        return RecoveryOutcome.SNAPSHOT_SEMANTIC_FAILURE, True
    return RecoveryOutcome.SNAPSHOT_SEMANTIC_FAILURE, True


def _read_tip(conn: psycopg.Connection, stone_id: uuid.UUID) -> dict[str, Any]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT stone_id, seq, state_version, life_spent, action_count,
                   mass_dfix, consumed_ordinary_dfix, terminal_disposal_dfix,
                   occupied_count, iso_count, completed, event_chain_digest,
                   "L0", quarantined,
                   last_snapshot_id, last_snapshot_seq,
                   last_verified_physical_fingerprint,
                   last_verified_at_seq, last_verified_at_state_version,
                   asset_binary_sha256, hardness_lut_sha256, engine_version
            FROM stones
            WHERE stone_id = %s
            """,
            (stone_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise RecoveryHistoryIntegrityError(f"unknown stone_id={stone_id}")
    return row


def _list_published_candidates(
    conn: psycopg.Connection, stone_id: uuid.UUID
) -> list[SnapshotCandidate]:
    """List recovery bases: published objects not authorised for cleanup/purged.

    Gate 2.2.7: durable ``snapshot_cleanup_intents`` in authorized/object_deleted/
    completed exclude the snapshot from new recovery selection. Purged registry
    rows (``object_key IS NULL``) are already excluded.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT s.snapshot_id, s.stone_id, s.seq, s.state_version, s.object_key,
                   s.payload_sha256, s.physical_fingerprint, s.event_chain_digest,
                   s.asset_binary_sha256, s.hardness_lut_sha256, s.engine_version
            FROM stone_snapshots s
            WHERE s.stone_id = %s
              AND s.object_key IS NOT NULL
              AND s.object_purged_at IS NULL
              AND NOT EXISTS (
                SELECT 1 FROM snapshot_cleanup_intents i
                WHERE i.snapshot_id = s.snapshot_id
                  AND i.status IN ('authorized', 'object_deleted', 'completed')
              )
            ORDER BY s.seq DESC
            """,
            (stone_id,),
        )
        rows = cur.fetchall()
    out: list[SnapshotCandidate] = []
    for row in rows:
        if int(row["seq"]) != int(row["state_version"]):
            continue
        out.append(
            SnapshotCandidate(
                snapshot_id=row["snapshot_id"],
                stone_id=row["stone_id"],
                seq=int(row["seq"]),
                state_version=int(row["state_version"]),
                object_key=str(row["object_key"]),
                payload_sha256=str(row["payload_sha256"]),
                physical_fingerprint=str(row["physical_fingerprint"]),
                event_chain_digest=str(row["event_chain_digest"]),
                asset_binary_sha256=str(row["asset_binary_sha256"]),
                hardness_lut_sha256=str(row["hardness_lut_sha256"]),
                engine_version=str(row["engine_version"]),
            )
        )
    return out


def _validate_publication_pointer(
    tip: dict[str, Any], candidates: list[SnapshotCandidate]
) -> None:
    """Ensure last_snapshot_* agrees with its registry row when set."""
    ptr_id = tip["last_snapshot_id"]
    ptr_seq = tip["last_snapshot_seq"]
    if ptr_id is None and ptr_seq is None:
        return
    if ptr_id is None or ptr_seq is None:
        raise RecoveryHistoryIntegrityError(
            "last_snapshot_id / last_snapshot_seq pair partially set"
        )
    ptr_seq_i = int(ptr_seq)
    match = next((c for c in candidates if c.snapshot_id == ptr_id), None)
    if match is None:
        raise RecoveryHistoryIntegrityError(
            "last_snapshot_id references missing stone_snapshots row"
        )
    if match.seq != ptr_seq_i:
        raise RecoveryHistoryIntegrityError(
            f"last_snapshot_seq ({ptr_seq_i}) disagrees with registry seq ({match.seq})"
        )
    if candidates and candidates[0].seq != ptr_seq_i:
        raise RecoveryHistoryIntegrityError(
            "newest published snapshot seq disagrees with last_snapshot_seq"
        )


def _state_matches_tip(state: StoneState, tip: dict[str, Any], digest: str) -> bool:
    return (
        int(state.state_version) == int(tip["seq"])
        and int(state.state_version) == int(tip["state_version"])
        and int(state.life_spent) == int(tip["life_spent"])
        and int(state.action_count) == int(tip["action_count"])
        and int(state.mass_dfix) == int(tip["mass_dfix"])
        and int(state.consumed_ordinary) == int(tip["consumed_ordinary_dfix"])
        and int(state.terminal_disposal) == int(tip["terminal_disposal_dfix"])
        and int(state.occupied_count) == int(tip["occupied_count"])
        and int(state.iso_count) == int(tip["iso_count"])
        and bool(state.completed) == bool(tip["completed"])
        and digest == str(tip["event_chain_digest"])
    )


def _load_state_from_verified(
    *,
    storage: ObjectStorage,
    artifact: VerifiedSnapshotArtifact,
    asset: LoadedStoneAsset,
    use_fast_core: bool,
) -> StoneState:
    try:
        retrieved = storage.get(artifact.object_key)
    except ObjectNotFoundError as exc:
        raise SnapshotObjectMissingError(
            f"snapshot object missing after selection: {artifact.object_key}"
        ) from exc
    except ObjectStorageFailureError as exc:
        raise SnapshotStorageTransientError(str(exc)) from exc
    state = StoneState.from_snapshot(
        retrieved.payload,
        asset.hardness_q8,
        verify_invariants=True,
        use_fast_core=use_fast_core,
    )
    if state.state_version != artifact.seq:
        raise SnapshotIdentityMismatchError(
            f"loaded state_version {state.state_version} != artifact seq {artifact.seq}"
        )
    if state.physical_fingerprint() != artifact.physical_fingerprint:
        raise SnapshotMetadataMismatchError(
            "reloaded DENTSNP1 fingerprint diverges from verified artifact"
        )
    return state


def _reconstruct_from_candidate(
    *,
    dsn: str,
    storage: ObjectStorage,
    asset: LoadedStoneAsset,
    candidate: SnapshotCandidate,
    tip_seq: int,
    expected_engine_version: str,
    use_fast_core: bool,
    mid_replay_hook: Callable[[], None] | None = None,
) -> _PrivateReconstruction:
    if candidate.seq > tip_seq:
        raise RecoveryHistoryIntegrityError(
            f"snapshot seq {candidate.seq} ahead of tip {tip_seq}"
        )

    artifact = verify_stored_snapshot(
        dsn=dsn,
        storage=storage,
        object_key=candidate.object_key,
        asset=asset,
        expected_stone_id=candidate.stone_id,
        expected_seq=candidate.seq,
        expected_state_version=candidate.state_version,
        expected_engine_version=expected_engine_version,
        use_fast_core=use_fast_core,
    )
    if (
        artifact.content_sha256 != candidate.payload_sha256
        or artifact.physical_fingerprint != candidate.physical_fingerprint
        or artifact.event_chain_digest != candidate.event_chain_digest
        or artifact.asset_binary_sha256 != candidate.asset_binary_sha256
        or artifact.hardness_lut_sha256 != candidate.hardness_lut_sha256
        or artifact.physics_engine_version != candidate.engine_version
    ):
        raise SnapshotIdentityMismatchError(
            "verified artifact disagrees with stone_snapshots registry identity"
        )

    state = _load_state_from_verified(
        storage=storage,
        artifact=artifact,
        asset=asset,
        use_fast_core=use_fast_core,
    )

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        result = replay_events_after(
            conn,
            stone_id=candidate.stone_id,
            state=state,
            baseline_event_chain_digest=artifact.event_chain_digest,
            target_seq=tip_seq,
            expected_engine_version=expected_engine_version,
            compute_tip_fingerprint=True,
            mid_replay_hook=mid_replay_hook,
        )

    assert result.tip_physical_fingerprint is not None
    return _PrivateReconstruction(
        state=result.state,
        tip_event_chain_digest=result.tip_event_chain_digest,
        tip_physical_fingerprint=result.tip_physical_fingerprint,
        baseline_seq=candidate.seq,
        events_replayed=tip_seq - candidate.seq,
        source=RecoverySource.SNAPSHOT,
        snapshot_id=candidate.snapshot_id,
        snapshot_seq=candidate.seq,
        snapshot_object_key=candidate.object_key,
        artifact=artifact,
        fallback_required=False,
    )


def _reconstruct_from_genesis(
    *,
    dsn: str,
    asset: LoadedStoneAsset,
    stone_id: uuid.UUID,
    tip_seq: int,
    expected_engine_version: str,
    asset_binary_sha256: str,
    hardness_sha256: str,
) -> _PrivateReconstruction:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        result = reconstruct_to_seq(
            conn,
            stone_id=stone_id,
            asset=asset,
            target_seq=tip_seq,
            expected_engine_version=expected_engine_version,
            asset_binary_sha256=asset_binary_sha256,
            hardness_sha256=hardness_sha256,
            compute_tip_fingerprint=True,
        )
    assert result.tip_physical_fingerprint is not None
    return _PrivateReconstruction(
        state=result.state,
        tip_event_chain_digest=result.tip_event_chain_digest,
        tip_physical_fingerprint=result.tip_physical_fingerprint,
        baseline_seq=0,
        events_replayed=tip_seq,
        source=RecoverySource.GENESIS,
        snapshot_id=None,
        snapshot_seq=None,
        snapshot_object_key=None,
        artifact=None,
        fallback_required=False,
    )


def _extend_private(
    *,
    dsn: str,
    stone_id: uuid.UUID,
    private: _PrivateReconstruction,
    new_tip_seq: int,
    expected_engine_version: str,
) -> _PrivateReconstruction:
    if new_tip_seq < private.state.state_version:
        raise RecoveryHistoryIntegrityError(
            f"tip regressed from {private.state.state_version} to {new_tip_seq}"
        )
    if new_tip_seq == private.state.state_version:
        return private
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        result = replay_events_after(
            conn,
            stone_id=stone_id,
            state=private.state,
            baseline_event_chain_digest=private.tip_event_chain_digest,
            target_seq=new_tip_seq,
            expected_engine_version=expected_engine_version,
            compute_tip_fingerprint=True,
        )
    assert result.tip_physical_fingerprint is not None
    return _PrivateReconstruction(
        state=result.state,
        tip_event_chain_digest=result.tip_event_chain_digest,
        tip_physical_fingerprint=result.tip_physical_fingerprint,
        baseline_seq=private.baseline_seq,
        events_replayed=new_tip_seq - private.baseline_seq,
        source=private.source,
        snapshot_id=private.snapshot_id,
        snapshot_seq=private.snapshot_seq,
        snapshot_object_key=private.snapshot_object_key,
        artifact=private.artifact,
        fallback_required=private.fallback_required,
    )


def _advance_watermark(
    cur,
    *,
    stone_id: uuid.UUID,
    tip_seq: int,
    fingerprint: str,
) -> bool:
    """Monotonic last_verified_* advance; never touches last_snapshot_*."""
    cur.execute(
        """
        UPDATE stones SET
          last_verified_physical_fingerprint = CASE
            WHEN last_verified_at_seq < %s THEN %s
            ELSE last_verified_physical_fingerprint
          END,
          last_verified_at_seq = CASE
            WHEN last_verified_at_seq < %s THEN %s
            ELSE last_verified_at_seq
          END,
          last_verified_at_state_version = CASE
            WHEN last_verified_at_seq < %s THEN %s
            ELSE last_verified_at_state_version
          END,
          updated_at = now()
        WHERE stone_id = %s
          AND last_verified_at_seq < %s
        """,
        (
            tip_seq,
            fingerprint,
            tip_seq,
            tip_seq,
            tip_seq,
            tip_seq,
            stone_id,
            tip_seq,
        ),
    )
    return cur.rowcount == 1


def _failure_result(
    *,
    stone_id: uuid.UUID,
    tip: dict[str, Any] | None,
    outcome: RecoveryOutcome,
    detail: str,
    attempts: list[CandidateAttempt],
    transient_failures: list[str],
    fallback_required: bool = False,
) -> RecoveryResult:
    tip_seq = int(tip["seq"]) if tip is not None else -1
    tip_sv = int(tip["state_version"]) if tip is not None else -1
    return RecoveryResult(
        stone_id=stone_id,
        outcome=outcome,
        success=False,
        original_tip_seq=tip_seq,
        original_tip_state_version=tip_sv,
        recovered_seq=None,
        recovered_state_version=None,
        recovery_source=None,
        snapshot_seq=None,
        snapshot_id=None,
        snapshot_object_key=None,
        events_replayed=0,
        life_spent=None,
        life_remaining=None,
        consumed_ordinary=None,
        terminal_disposal=None,
        mass_dfix=None,
        occupied_count=None,
        iso_count=None,
        completed=None,
        physical_fingerprint=None,
        event_chain_digest=None,
        fallback_required=fallback_required,
        watermark_advanced=False,
        cache_installed=False,
        detail=detail,
        attempts=tuple(attempts),
        transient_failures=tuple(transient_failures),
    )


def _success_outcome(
    private: _PrivateReconstruction, *, tried_newer_failed: bool
) -> RecoveryOutcome:
    if private.source == RecoverySource.GENESIS:
        return RecoveryOutcome.SUCCESS_GENESIS
    if tried_newer_failed or private.fallback_required:
        return RecoveryOutcome.SUCCESS_FALLBACK_SNAPSHOT
    return RecoveryOutcome.SUCCESS_SNAPSHOT


def recover_stone_state(
    *,
    dsn: str,
    storage: ObjectStorage,
    asset: LoadedStoneAsset,
    stone_id: uuid.UUID,
    cache: StoneCache,
    expected_engine_version: str = PHYSICS_ENGINE_VERSION,
    use_fast_core: bool = True,
    max_tip_extension_retries: int = 8,
    quarantine_on_history_failure: bool = True,
    pre_install_hook: Callable[[], None] | None = None,
    after_private_reconstruct_hook: Callable[[], None] | None = None,
    mid_replay_hook: Callable[[], None] | None = None,
) -> RecoveryResult:
    """Recover authoritative physical state into ``cache`` for ``stone_id``.

    All storage I/O, DENTSNP1 parsing, replay and fingerprint work runs privately
    outside ``transition_lock``. Installation uses short ``FOR UPDATE`` then
    ``transition_lock`` (same order as strikes). Failures before successful
    install leave the existing cache entry unchanged.

    ``after_private_reconstruct_hook`` is test-only coordination after a private
    reconstruction succeeds and before the install loop.
    """
    attempts: list[CandidateAttempt] = []
    transient_failures: list[str] = []
    asset_bin = asset.binary_file_sha256
    hard_sha = hardness_lut_sha256(asset)

    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            tip = _read_tip(conn, stone_id)
            candidates = _list_published_candidates(conn, stone_id)
            _validate_publication_pointer(tip, candidates)
    except RecoveryHistoryIntegrityError as exc:
        return _failure_result(
            stone_id=stone_id,
            tip=None,
            outcome=RecoveryOutcome.POINTER_INCONSISTENCY,
            detail=str(exc),
            attempts=attempts,
            transient_failures=transient_failures,
        )
    except Exception as exc:  # noqa: BLE001
        return _failure_result(
            stone_id=stone_id,
            tip=None,
            outcome=RecoveryOutcome.DATABASE_FAILURE,
            detail=str(exc),
            attempts=attempts,
            transient_failures=transient_failures,
        )

    if bool(tip["quarantined"]):
        return _failure_result(
            stone_id=stone_id,
            tip=tip,
            outcome=RecoveryOutcome.FAILED_CLOSED,
            detail="stone already quarantined",
            attempts=attempts,
            transient_failures=transient_failures,
        )

    original_tip_seq = int(tip["seq"])
    private: _PrivateReconstruction | None = None
    tried_newer_failed = False
    saw_permanent_snapshot_failure = False
    only_transient = True

    for candidate in candidates:
        try:
            private = _reconstruct_from_candidate(
                dsn=dsn,
                storage=storage,
                asset=asset,
                candidate=candidate,
                tip_seq=original_tip_seq,
                expected_engine_version=expected_engine_version,
                use_fast_core=use_fast_core,
                mid_replay_hook=mid_replay_hook,
            )
            mid_replay_hook = None  # fire at most once across candidates
            private.fallback_required = tried_newer_failed
            attempts.append(
                CandidateAttempt(
                    seq=candidate.seq,
                    snapshot_id=candidate.snapshot_id,
                    object_key=candidate.object_key,
                    permanent_failure=False,
                    outcome=(
                        RecoveryOutcome.SUCCESS_FALLBACK_SNAPSHOT
                        if tried_newer_failed
                        else RecoveryOutcome.SUCCESS_SNAPSHOT
                    ),
                    detail="candidate accepted",
                )
            )
            only_transient = False
            break
        except (
            SnapshotObjectMissingError,
            SnapshotByteIntegrityError,
            SnapshotArtifactError,
            SnapshotIdentityMismatchError,
            SnapshotMetadataMismatchError,
            SnapshotStorageTransientError,
            SnapshotVerificationError,
        ) as exc:
            outcome, permanent = _classify_snapshot_error(exc)
            attempts.append(
                CandidateAttempt(
                    seq=candidate.seq,
                    snapshot_id=candidate.snapshot_id,
                    object_key=candidate.object_key,
                    permanent_failure=permanent,
                    outcome=outcome,
                    detail=str(exc),
                )
            )
            if permanent:
                saw_permanent_snapshot_failure = True
                only_transient = False
                tried_newer_failed = True
                continue
            transient_failures.append(f"seq={candidate.seq}: {exc}")
            tried_newer_failed = True
            # Transient: still try older eligible snapshots, then genesis.
            continue
        except ReconstructionError as exc:
            attempts.append(
                CandidateAttempt(
                    seq=candidate.seq,
                    snapshot_id=candidate.snapshot_id,
                    object_key=candidate.object_key,
                    permanent_failure=True,
                    outcome=RecoveryOutcome.EVENT_REPLAY_FAILURE,
                    detail=str(exc),
                )
            )
            saw_permanent_snapshot_failure = True
            only_transient = False
            tried_newer_failed = True
            continue
        except RecoveryProcessInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001
            attempts.append(
                CandidateAttempt(
                    seq=candidate.seq,
                    snapshot_id=candidate.snapshot_id,
                    object_key=candidate.object_key,
                    permanent_failure=False,
                    outcome=RecoveryOutcome.DATABASE_FAILURE,
                    detail=str(exc),
                )
            )
            transient_failures.append(f"seq={candidate.seq}: {exc}")
            tried_newer_failed = True
            continue

    if private is None:
        # Genesis fallback when no usable snapshot remains.
        if candidates and only_transient and not saw_permanent_snapshot_failure:
            # All candidates failed transiently — still attempt genesis (no storage).
            pass
        try:
            private = _reconstruct_from_genesis(
                dsn=dsn,
                asset=asset,
                stone_id=stone_id,
                tip_seq=original_tip_seq,
                expected_engine_version=expected_engine_version,
                asset_binary_sha256=asset_bin,
                hardness_sha256=hard_sha,
            )
            private.fallback_required = bool(candidates) or tried_newer_failed
            attempts.append(
                CandidateAttempt(
                    seq=0,
                    snapshot_id=None,
                    object_key=None,
                    permanent_failure=False,
                    outcome=RecoveryOutcome.SUCCESS_GENESIS,
                    detail="genesis replay accepted",
                )
            )
        except ReconstructionError as exc:
            if quarantine_on_history_failure:
                try:
                    with psycopg.connect(dsn) as conn:
                        conn.execute(
                            "UPDATE stones SET quarantined = true WHERE stone_id = %s",
                            (stone_id,),
                        )
                        conn.commit()
                    cache.quarantine(stone_id)
                except Exception:  # noqa: BLE001
                    pass
            return _failure_result(
                stone_id=stone_id,
                tip=tip,
                outcome=RecoveryOutcome.AUTHORITATIVE_EVENT_CHAIN_FAILURE,
                detail=str(exc),
                attempts=attempts,
                transient_failures=transient_failures,
                fallback_required=True,
            )
        except Exception as exc:  # noqa: BLE001
            return _failure_result(
                stone_id=stone_id,
                tip=tip,
                outcome=RecoveryOutcome.DATABASE_FAILURE,
                detail=str(exc),
                attempts=attempts,
                transient_failures=transient_failures,
                fallback_required=True,
            )

    assert private is not None

    if after_private_reconstruct_hook is not None:
        after_private_reconstruct_hook()
        after_private_reconstruct_hook = None  # fire once

    # Tip recheck + short install section.
    watermark_advanced = False
    for _ in range(max_tip_extension_retries):
        if pre_install_hook is not None:
            pre_install_hook()
            pre_install_hook = None  # fire once

        try:
            with psycopg.connect(dsn, row_factory=dict_row) as conn:
                conn.execute("BEGIN")
                try:
                    with conn.cursor(row_factory=dict_row) as cur:
                        cur.execute(
                            """
                            SELECT stone_id, seq, state_version, life_spent, action_count,
                                   mass_dfix, consumed_ordinary_dfix, terminal_disposal_dfix,
                                   occupied_count, iso_count, completed, event_chain_digest,
                                   "L0", quarantined,
                                   last_snapshot_id, last_snapshot_seq,
                                   last_verified_physical_fingerprint,
                                   last_verified_at_seq, last_verified_at_state_version
                            FROM stones
                            WHERE stone_id = %s
                            FOR UPDATE
                            """,
                            (stone_id,),
                        )
                        locked = cur.fetchone()
                        if locked is None:
                            conn.rollback()
                            return _failure_result(
                                stone_id=stone_id,
                                tip=tip,
                                outcome=RecoveryOutcome.DATABASE_FAILURE,
                                detail="stone disappeared during recovery",
                                attempts=attempts,
                                transient_failures=transient_failures,
                            )
                        if bool(locked["quarantined"]):
                            conn.rollback()
                            return _failure_result(
                                stone_id=stone_id,
                                tip=locked,
                                outcome=RecoveryOutcome.FAILED_CLOSED,
                                detail="stone quarantined during recovery",
                                attempts=attempts,
                                transient_failures=transient_failures,
                            )

                        tip_now = int(locked["seq"])
                        if tip_now > private.state.state_version:
                            # Concurrent advancement — extend privately outside this TX.
                            conn.rollback()
                            try:
                                private = _extend_private(
                                    dsn=dsn,
                                    stone_id=stone_id,
                                    private=private,
                                    new_tip_seq=tip_now,
                                    expected_engine_version=expected_engine_version,
                                )
                            except ReconstructionError as exc:
                                if quarantine_on_history_failure:
                                    try:
                                        with psycopg.connect(dsn) as qconn:
                                            qconn.execute(
                                                "UPDATE stones SET quarantined = true "
                                                "WHERE stone_id = %s",
                                                (stone_id,),
                                            )
                                            qconn.commit()
                                        cache.quarantine(stone_id)
                                    except Exception:  # noqa: BLE001
                                        pass
                                return _failure_result(
                                    stone_id=stone_id,
                                    tip=locked,
                                    outcome=RecoveryOutcome.AUTHORITATIVE_EVENT_CHAIN_FAILURE,
                                    detail=str(exc),
                                    attempts=attempts,
                                    transient_failures=transient_failures,
                                    fallback_required=private.fallback_required,
                                )
                            continue

                        if tip_now < private.state.state_version:
                            conn.rollback()
                            return _failure_result(
                                stone_id=stone_id,
                                tip=locked,
                                outcome=RecoveryOutcome.TIP_MISMATCH,
                                detail=(
                                    f"recovered seq {private.state.state_version} "
                                    f"ahead of tip {tip_now}"
                                ),
                                attempts=attempts,
                                transient_failures=transient_failures,
                                fallback_required=private.fallback_required,
                            )

                        if not _state_matches_tip(
                            private.state, locked, private.tip_event_chain_digest
                        ):
                            conn.rollback()
                            if quarantine_on_history_failure:
                                try:
                                    with psycopg.connect(dsn) as qconn:
                                        qconn.execute(
                                            "UPDATE stones SET quarantined = true "
                                            "WHERE stone_id = %s",
                                            (stone_id,),
                                        )
                                        qconn.commit()
                                    cache.quarantine(stone_id)
                                except Exception:  # noqa: BLE001
                                    pass
                            return _failure_result(
                                stone_id=stone_id,
                                tip=locked,
                                outcome=RecoveryOutcome.AUTHORITATIVE_EVENT_CHAIN_FAILURE,
                                detail="recovered state disagrees with authoritative tip",
                                attempts=attempts,
                                transient_failures=transient_failures,
                                fallback_required=private.fallback_required,
                            )

                        # Install under transition_lock while holding FOR UPDATE.
                        cache_installed = False
                        existing = None
                        with cache.transition_lock(stone_id):
                            existing = cache.get(stone_id)
                            if (
                                existing is not None
                                and existing.state_version > private.state.state_version
                            ):
                                conn.rollback()
                                return _failure_result(
                                    stone_id=stone_id,
                                    tip=locked,
                                    outcome=RecoveryOutcome.CACHE_REGRESSION_BLOCKED,
                                    detail=(
                                        f"cache seq {existing.state_version} newer than "
                                        f"recovered {private.state.state_version}"
                                    ),
                                    attempts=attempts,
                                    transient_failures=transient_failures,
                                    fallback_required=private.fallback_required,
                                )
                            if (
                                existing is None
                                or existing.state_version < private.state.state_version
                                or cache.is_quarantined(stone_id)
                            ):
                                cache.set(stone_id, private.state)
                                cache_installed = True
                            # else: idempotent — cache already matches tip

                            watermark_advanced = _advance_watermark(
                                cur,
                                stone_id=stone_id,
                                tip_seq=tip_now,
                                fingerprint=private.tip_physical_fingerprint,
                            )
                        conn.commit()

                        outcome = _success_outcome(
                            private, tried_newer_failed=tried_newer_failed
                        )
                        l0 = int(locked["L0"])
                        fb = bool(
                            private.fallback_required
                            or tried_newer_failed
                            or (
                                private.source == RecoverySource.GENESIS
                                and bool(candidates)
                            )
                        )
                        return RecoveryResult(
                            stone_id=stone_id,
                            outcome=outcome,
                            success=True,
                            original_tip_seq=original_tip_seq,
                            original_tip_state_version=int(tip["state_version"]),
                            recovered_seq=int(private.state.state_version),
                            recovered_state_version=int(private.state.state_version),
                            recovery_source=private.source,
                            snapshot_seq=private.snapshot_seq,
                            snapshot_id=private.snapshot_id,
                            snapshot_object_key=private.snapshot_object_key,
                            events_replayed=private.events_replayed,
                            life_spent=int(private.state.life_spent),
                            life_remaining=l0 - int(private.state.life_spent),
                            consumed_ordinary=int(private.state.consumed_ordinary),
                            terminal_disposal=int(private.state.terminal_disposal),
                            mass_dfix=int(private.state.mass_dfix),
                            occupied_count=int(private.state.occupied_count),
                            iso_count=int(private.state.iso_count),
                            completed=bool(private.state.completed),
                            physical_fingerprint=private.tip_physical_fingerprint,
                            event_chain_digest=private.tip_event_chain_digest,
                            fallback_required=fb,
                            watermark_advanced=watermark_advanced,
                            cache_installed=cache_installed
                            or (
                                existing is not None
                                and existing.state_version == private.state.state_version
                            ),
                            detail="recovery installed",
                            attempts=tuple(attempts),
                            transient_failures=tuple(transient_failures),
                        )
                except Exception:
                    conn.rollback()
                    raise
        except RecoveryHistoryIntegrityError as exc:
            return _failure_result(
                stone_id=stone_id,
                tip=tip,
                outcome=RecoveryOutcome.AUTHORITATIVE_EVENT_CHAIN_FAILURE,
                detail=str(exc),
                attempts=attempts,
                transient_failures=transient_failures,
                fallback_required=private.fallback_required,
            )
        except Exception as exc:  # noqa: BLE001
            return _failure_result(
                stone_id=stone_id,
                tip=tip,
                outcome=RecoveryOutcome.DATABASE_FAILURE,
                detail=str(exc),
                attempts=attempts,
                transient_failures=transient_failures,
                fallback_required=private.fallback_required,
            )

    return _failure_result(
        stone_id=stone_id,
        tip=tip,
        outcome=RecoveryOutcome.TIP_MISMATCH,
        detail="tip kept advancing beyond recovery extension budget",
        attempts=attempts,
        transient_failures=transient_failures,
        fallback_required=private.fallback_required,
    )
