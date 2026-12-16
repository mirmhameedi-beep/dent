"""Gate 2.2.5 — verify stored DENTSNP1 objects and CAS-publish latest pointer.

Storage retrieval, DENTSNP1 parsing and physical verification happen outside
PostgreSQL publication transactions and outside StoneCache.transition_lock.
Object-storage I/O is never performed while the publication transaction is open.

A successfully stored object is not verified or publishable until this gate
accepts it. Publication never regresses ``last_snapshot_seq``.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

import psycopg
from psycopg import errors as pg_errors
from psycopg.rows import dict_row

from physics.asset import LoadedStoneAsset
from physics.constants import SNAPSHOT_FORMAT_VERSION, SNAPSHOT_MAGIC
from physics.state import StoneState

from .contracts import PHYSICS_ENGINE_VERSION
from .object_storage import (
    DENTSNP1_CONTENT_TYPE,
    ImmutableObjectMetadata,
    ObjectIntegrityError,
    ObjectNotFoundError,
    ObjectStorage,
    ObjectStorageError,
    ObjectStorageFailureError,
    RetrievedObject,
    snapshot_object_key,
)
from .pinned_capture import CaptureError, read_pin_metadata
from .reconstruction import (
    ReconstructionError,
    hardness_lut_sha256,
    reconstruct_to_seq,
)


class SnapshotVerificationError(Exception):
    """Base class for Gate 2.2.5 verification / publication failures."""


class SnapshotObjectMissingError(SnapshotVerificationError):
    """Object key not found in storage."""


class SnapshotStorageTransientError(SnapshotVerificationError):
    """Transient storage backend failure (not permanent artifact corruption)."""


class SnapshotByteIntegrityError(SnapshotVerificationError):
    """Stored bytes failed size / SHA-256 / key-identity checks."""


class SnapshotArtifactError(SnapshotVerificationError):
    """Malformed, unsupported, or semantically invalid DENTSNP1 artifact."""


class SnapshotMetadataMismatchError(SnapshotVerificationError):
    """Artifact disagrees with authoritative historical PostgreSQL metadata."""


class SnapshotIdentityMismatchError(SnapshotVerificationError):
    """Asset, hardness, engine, stone, or sequence identity mismatch."""


class SnapshotPublicationError(SnapshotVerificationError):
    """PostgreSQL publication / CAS failure."""


class SnapshotSameSeqConflictError(SnapshotPublicationError):
    """Same sequence already published with a different artifact."""


class PublishStatus(str, Enum):
    PUBLISHED = "published"
    IDEMPOTENT = "idempotent"
    SUPERSEDED = "superseded"


@dataclass(frozen=True, slots=True)
class VerifiedSnapshotArtifact:
    """Successfully verified snapshot candidate (not yet published)."""

    stone_id: uuid.UUID
    seq: int
    state_version: int
    object_key: str
    content_sha256: str
    size_bytes: int
    content_type: str
    physical_fingerprint: str
    event_chain_digest: str
    life_spent: int
    action_count: int
    mass_dfix: int
    occupied_count: int
    iso_count: int
    completed: bool
    consumed_ordinary: int
    terminal_disposal: int
    L0: int
    M0_dfix: int
    q_base: int
    remainder: int
    asset_binary_sha256: str
    hardness_lut_sha256: str
    physics_engine_version: str
    format_magic: str
    format_version: int


@dataclass(frozen=True, slots=True)
class PublishResult:
    status: PublishStatus
    snapshot_id: uuid.UUID
    stone_id: uuid.UUID
    seq: int
    state_version: int
    object_key: str
    physical_fingerprint: str
    last_snapshot_seq: int
    last_verified_at_seq: int
    superseded_by_seq: int | None = None


def _expected_key(meta: ImmutableObjectMetadata) -> str:
    return snapshot_object_key(
        meta.stone_id,
        seq=meta.seq,
        state_version=meta.state_version,
        format_version=meta.format_version,
    )


def verify_stored_snapshot(
    *,
    dsn: str,
    storage: ObjectStorage,
    object_key: str,
    asset: LoadedStoneAsset,
    expected_stone_id: uuid.UUID,
    expected_seq: int,
    expected_state_version: int | None = None,
    expected_engine_version: str = PHYSICS_ENGINE_VERSION,
    use_fast_core: bool = True,
) -> VerifiedSnapshotArtifact:
    """Retrieve, parse and historically verify a stored DENTSNP1 object.

    Does not acquire ``transition_lock`` and does not write PostgreSQL.
    Does not quarantine the stone on failure.
    """
    expected_sv = (
        expected_seq if expected_state_version is None else int(expected_state_version)
    )
    if expected_seq != expected_sv:
        raise SnapshotIdentityMismatchError(
            f"expected seq ({expected_seq}) != state_version ({expected_sv})"
        )
    expected_key = snapshot_object_key(
        expected_stone_id,
        seq=expected_seq,
        state_version=expected_sv,
    )
    if object_key != expected_key:
        raise SnapshotByteIntegrityError(
            f"object key mismatch: got {object_key!r} expected {expected_key!r}"
        )

    # --- storage retrieval (byte integrity via Gate 2.2.4) ---
    try:
        retrieved: RetrievedObject = storage.get(object_key)
    except ObjectNotFoundError as exc:
        raise SnapshotObjectMissingError(str(exc)) from exc
    except ObjectIntegrityError as exc:
        raise SnapshotByteIntegrityError(str(exc)) from exc
    except ObjectStorageFailureError as exc:
        raise SnapshotStorageTransientError(str(exc)) from exc
    except ObjectStorageError as exc:
        raise SnapshotStorageTransientError(str(exc)) from exc

    meta = retrieved.metadata
    payload = retrieved.payload
    if not payload:
        raise SnapshotByteIntegrityError("retrieved payload is empty")
    if meta.stone_id != expected_stone_id:
        raise SnapshotIdentityMismatchError("stored metadata stone_id mismatch")
    if meta.seq != expected_seq or meta.state_version != expected_sv:
        raise SnapshotIdentityMismatchError(
            "stored metadata seq/state_version mismatch"
        )
    if meta.content_type != DENTSNP1_CONTENT_TYPE:
        raise SnapshotByteIntegrityError(
            f"unexpected content_type {meta.content_type!r}"
        )
    if meta.format_magic != SNAPSHOT_MAGIC.decode("ascii"):
        raise SnapshotByteIntegrityError("format_magic mismatch")
    if meta.format_version != SNAPSHOT_FORMAT_VERSION:
        raise SnapshotByteIntegrityError("format_version mismatch")
    if retrieved.key != expected_key or _expected_key(meta) != expected_key:
        raise SnapshotByteIntegrityError("retrieved key/metadata identity mismatch")
    if meta.size_bytes != len(payload) or meta.content_sha256 != retrieved.metadata.content_sha256:
        raise SnapshotByteIntegrityError("retrieved metadata inconsistent with payload")

    expected_asset = asset.binary_file_sha256
    expected_hardness = hardness_lut_sha256(asset)

    # --- DENTSNP1 semantic verification via Stage 1 loader ---
    try:
        state = StoneState.from_snapshot(
            payload,
            asset.hardness_q8,
            verify_invariants=True,
            use_fast_core=use_fast_core,
        )
    except ValueError as exc:
        raise SnapshotArtifactError(f"DENTSNP1 verification failed: {exc}") from exc

    if state.state_version != expected_seq:
        raise SnapshotIdentityMismatchError(
            f"DENTSNP1 state_version {state.state_version} != expected {expected_seq}"
        )
    fp = state.physical_fingerprint()

    # --- authoritative historical metadata (short PG read; no FOR UPDATE) ---
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            pin = read_pin_metadata(
                conn,
                expected_stone_id,
                target_seq=expected_seq,
                expected_asset_binary_sha256=expected_asset,
                expected_hardness_lut_sha256=expected_hardness,
                expected_engine_version=expected_engine_version,
            )
    except CaptureError as exc:
        msg = str(exc)
        if "asset" in msg or "hardness" in msg or "engine" in msg:
            raise SnapshotIdentityMismatchError(msg) from exc
        raise SnapshotMetadataMismatchError(msg) from exc

    if pin.stone_id != expected_stone_id or pin.seq != expected_seq:
        raise SnapshotIdentityMismatchError("pin metadata identity mismatch")
    if pin.asset_binary_sha256 != expected_asset:
        raise SnapshotIdentityMismatchError("asset_binary_sha256 mismatch")
    if pin.hardness_lut_sha256 != expected_hardness:
        raise SnapshotIdentityMismatchError("hardness_lut_sha256 mismatch")
    if pin.physics_engine_version != expected_engine_version:
        raise SnapshotIdentityMismatchError("engine version mismatch")

    if state.L0 != pin.L0 or state.M0_dfix != pin.M0_dfix:
        raise SnapshotMetadataMismatchError("L0/M0 mismatch vs historical pin")
    if state.q_base != pin.q_base or state.remainder != pin.remainder:
        raise SnapshotMetadataMismatchError("Euclidean accounting mismatch vs pin")
    if state.life_spent != pin.life_spent or state.action_count != pin.action_count:
        raise SnapshotMetadataMismatchError("life/action mismatch vs historical pin")
    if state.mass_dfix != pin.mass_dfix:
        raise SnapshotMetadataMismatchError("mass mismatch vs historical pin")
    if state.consumed_ordinary != pin.consumed_ordinary:
        raise SnapshotMetadataMismatchError("ordinary consumption mismatch vs pin")
    if state.terminal_disposal != pin.terminal_disposal:
        raise SnapshotMetadataMismatchError("terminal disposal mismatch vs pin")
    if state.completed != pin.completed:
        raise SnapshotMetadataMismatchError("completed flag mismatch vs pin")
    if pin.occupied_count is not None and state.occupied_count != pin.occupied_count:
        raise SnapshotMetadataMismatchError("occupied_count mismatch vs pin")
    if pin.iso_count is not None and state.iso_count != pin.iso_count:
        raise SnapshotMetadataMismatchError("iso_count mismatch vs pin")

    # Event-chain at exact P — never substitute current tip digest.
    historical_digest = pin.event_chain_digest

    # Private reconstruction cross-check (no shared-cache install).
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            reconstructed = reconstruct_to_seq(
                conn,
                stone_id=expected_stone_id,
                asset=asset,
                target_seq=expected_seq,
                expected_engine_version=expected_engine_version,
                asset_binary_sha256=expected_asset,
                hardness_sha256=expected_hardness,
                compute_tip_fingerprint=True,
            )
    except ReconstructionError as exc:
        raise SnapshotMetadataMismatchError(
            f"historical reconstruction failed: {exc}"
        ) from exc

    private = reconstructed.state
    if reconstructed.tip_event_chain_digest != historical_digest:
        raise SnapshotMetadataMismatchError(
            "reconstructed event-chain digest mismatch at P "
            f"(got {reconstructed.tip_event_chain_digest}, want {historical_digest})"
        )
    if private.physical_fingerprint() != fp:
        raise SnapshotMetadataMismatchError(
            "reconstructed physical fingerprint diverges from DENTSNP1 artifact"
        )
    if (
        private.life_spent != state.life_spent
        or private.mass_dfix != state.mass_dfix
        or private.completed != state.completed
        or private.occupied_count != state.occupied_count
        or private.iso_count != state.iso_count
    ):
        raise SnapshotMetadataMismatchError(
            "reconstructed accounting diverges from DENTSNP1 artifact"
        )

    return VerifiedSnapshotArtifact(
        stone_id=expected_stone_id,
        seq=expected_seq,
        state_version=expected_sv,
        object_key=object_key,
        content_sha256=meta.content_sha256,
        size_bytes=meta.size_bytes,
        content_type=meta.content_type,
        physical_fingerprint=fp,
        event_chain_digest=historical_digest,
        life_spent=state.life_spent,
        action_count=state.action_count,
        mass_dfix=state.mass_dfix,
        occupied_count=state.occupied_count,
        iso_count=state.iso_count,
        completed=state.completed,
        consumed_ordinary=state.consumed_ordinary,
        terminal_disposal=state.terminal_disposal,
        L0=state.L0,
        M0_dfix=state.M0_dfix,
        q_base=state.q_base,
        remainder=state.remainder,
        asset_binary_sha256=expected_asset,
        hardness_lut_sha256=expected_hardness,
        physics_engine_version=expected_engine_version,
        format_magic=meta.format_magic,
        format_version=meta.format_version,
    )


def _rows_match_candidate(row: dict, candidate: VerifiedSnapshotArtifact) -> bool:
    return (
        str(row["object_key"]) == candidate.object_key
        and str(row["payload_sha256"]) == candidate.content_sha256
        and str(row["physical_fingerprint"]) == candidate.physical_fingerprint
        and str(row["event_chain_digest"]) == candidate.event_chain_digest
        and int(row["seq"]) == candidate.seq
        and int(row["state_version"]) == candidate.state_version
        and str(row["asset_binary_sha256"]) == candidate.asset_binary_sha256
        and str(row["hardness_lut_sha256"]) == candidate.hardness_lut_sha256
        and str(row["engine_version"]) == candidate.physics_engine_version
    )


def publish_verified_snapshot(
    conn: psycopg.Connection,
    candidate: VerifiedSnapshotArtifact,
    *,
    snapshot_id: uuid.UUID | None = None,
    after_stone_lock_hook: Callable[[], None] | None = None,
) -> PublishResult:
    """Monotonic CAS publication of a previously verified artifact.

    Requires an open connection. Performs no object-storage I/O.
    Caller commits/rolls back. Uses ``SELECT ... FOR UPDATE`` on the stone row.
    ``after_stone_lock_hook`` is test-only coordination after ``stones`` FOR UPDATE.
    """
    sid = snapshot_id or uuid.uuid4()
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT stone_id, seq, state_version,
                   last_snapshot_id, last_snapshot_seq,
                   last_verified_physical_fingerprint,
                   last_verified_at_seq, last_verified_at_state_version,
                   snapshot_schedule_baseline_seq,
                   snapshot_schedule_baseline_life_spent
            FROM stones
            WHERE stone_id = %s
            FOR UPDATE
            """,
            (candidate.stone_id,),
        )
        stone = cur.fetchone()
        if stone is None:
            raise SnapshotPublicationError(f"unknown stone_id={candidate.stone_id}")
        if after_stone_lock_hook is not None:
            after_stone_lock_hook()

        current_seq = stone["last_snapshot_seq"]
        current_seq_i = None if current_seq is None else int(current_seq)

        # Same-sequence path
        if current_seq_i is not None and current_seq_i == candidate.seq:
            cur.execute(
                """
                SELECT snapshot_id, object_key, payload_sha256, physical_fingerprint,
                       event_chain_digest, seq, state_version,
                       asset_binary_sha256, hardness_lut_sha256, engine_version
                FROM stone_snapshots
                WHERE stone_id = %s AND seq = %s
                """,
                (candidate.stone_id, candidate.seq),
            )
            existing = cur.fetchone()
            if existing is None:
                raise SnapshotPublicationError(
                    "last_snapshot_seq set but stone_snapshots row missing"
                )
            if not _rows_match_candidate(existing, candidate):
                raise SnapshotSameSeqConflictError(
                    f"conflicting artifact already published at seq={candidate.seq}"
                )
            return PublishResult(
                status=PublishStatus.IDEMPOTENT,
                snapshot_id=existing["snapshot_id"],
                stone_id=candidate.stone_id,
                seq=candidate.seq,
                state_version=candidate.state_version,
                object_key=candidate.object_key,
                physical_fingerprint=candidate.physical_fingerprint,
                last_snapshot_seq=candidate.seq,
                last_verified_at_seq=int(stone["last_verified_at_seq"]),
            )

        # Older than already-published pointer
        if current_seq_i is not None and current_seq_i > candidate.seq:
            return PublishResult(
                status=PublishStatus.SUPERSEDED,
                snapshot_id=stone["last_snapshot_id"],
                stone_id=candidate.stone_id,
                seq=candidate.seq,
                state_version=candidate.state_version,
                object_key=candidate.object_key,
                physical_fingerprint=candidate.physical_fingerprint,
                last_snapshot_seq=current_seq_i,
                last_verified_at_seq=int(stone["last_verified_at_seq"]),
                superseded_by_seq=current_seq_i,
            )

        # Insert registry row (or confirm identical existing unpublished orphan)
        cur.execute(
            """
            SELECT snapshot_id, object_key, payload_sha256, physical_fingerprint,
                   event_chain_digest, seq, state_version,
                   asset_binary_sha256, hardness_lut_sha256, engine_version
            FROM stone_snapshots
            WHERE stone_id = %s AND seq = %s
            """,
            (candidate.stone_id, candidate.seq),
        )
        prior = cur.fetchone()
        if prior is not None:
            if not _rows_match_candidate(prior, candidate):
                raise SnapshotSameSeqConflictError(
                    f"conflicting stone_snapshots row at seq={candidate.seq}"
                )
            sid = prior["snapshot_id"]
        else:
            cur.execute("SAVEPOINT snap_insert")
            try:
                cur.execute(
                    """
                    INSERT INTO stone_snapshots (
                      snapshot_id, stone_id, seq, state_version,
                      life_spent, action_count, mass_dfix, engine_version,
                      asset_binary_sha256, hardness_lut_sha256,
                      event_chain_digest, physical_fingerprint,
                      payload, payload_sha256, object_key, content_type
                    ) VALUES (
                      %s,%s,%s,%s,
                      %s,%s,%s,%s,
                      %s,%s,
                      %s,%s,
                      NULL,%s,%s,%s
                    )
                    """,
                    (
                        sid,
                        candidate.stone_id,
                        candidate.seq,
                        candidate.state_version,
                        candidate.life_spent,
                        candidate.action_count,
                        candidate.mass_dfix,
                        candidate.physics_engine_version,
                        candidate.asset_binary_sha256,
                        candidate.hardness_lut_sha256,
                        candidate.event_chain_digest,
                        candidate.physical_fingerprint,
                        candidate.content_sha256,
                        candidate.object_key,
                        candidate.content_type,
                    ),
                )
                cur.execute("RELEASE SAVEPOINT snap_insert")
            except pg_errors.UniqueViolation:
                cur.execute("ROLLBACK TO SAVEPOINT snap_insert")
                cur.execute(
                    """
                    SELECT snapshot_id, object_key, payload_sha256, physical_fingerprint,
                           event_chain_digest, seq, state_version,
                           asset_binary_sha256, hardness_lut_sha256, engine_version
                    FROM stone_snapshots
                    WHERE stone_id = %s AND seq = %s
                    """,
                    (candidate.stone_id, candidate.seq),
                )
                raced = cur.fetchone()
                if raced is None or not _rows_match_candidate(raced, candidate):
                    raise SnapshotSameSeqConflictError(
                        f"conflicting stone_snapshots row at seq={candidate.seq}"
                    )
                sid = raced["snapshot_id"]

        # CAS pointer advance — never regress
        cur.execute(
            """
            UPDATE stones SET
              last_snapshot_id = %s,
              last_snapshot_seq = %s,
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
              snapshot_schedule_baseline_seq = %s,
              snapshot_schedule_baseline_life_spent = %s,
              snapshot_schedule_baseline_at = now(),
              updated_at = now()
            WHERE stone_id = %s
              AND (last_snapshot_seq IS NULL OR last_snapshot_seq < %s)
            """,
            (
                sid,
                candidate.seq,
                candidate.seq,
                candidate.physical_fingerprint,
                candidate.seq,
                candidate.seq,
                candidate.seq,
                candidate.seq,
                candidate.seq,
                candidate.life_spent,
                candidate.stone_id,
                candidate.seq,
            ),
        )
        if cur.rowcount != 1:
            # Lost race to a newer publisher
            cur.execute(
                """
                SELECT last_snapshot_id, last_snapshot_seq, last_verified_at_seq
                FROM stones WHERE stone_id = %s
                """,
                (candidate.stone_id,),
            )
            after = cur.fetchone()
            after_seq = after["last_snapshot_seq"]
            after_i = None if after_seq is None else int(after_seq)
            if after_i is not None and after_i > candidate.seq:
                return PublishResult(
                    status=PublishStatus.SUPERSEDED,
                    snapshot_id=after["last_snapshot_id"],
                    stone_id=candidate.stone_id,
                    seq=candidate.seq,
                    state_version=candidate.state_version,
                    object_key=candidate.object_key,
                    physical_fingerprint=candidate.physical_fingerprint,
                    last_snapshot_seq=after_i,
                    last_verified_at_seq=int(after["last_verified_at_seq"]),
                    superseded_by_seq=after_i,
                )
            if after_i == candidate.seq:
                return PublishResult(
                    status=PublishStatus.IDEMPOTENT,
                    snapshot_id=after["last_snapshot_id"],
                    stone_id=candidate.stone_id,
                    seq=candidate.seq,
                    state_version=candidate.state_version,
                    object_key=candidate.object_key,
                    physical_fingerprint=candidate.physical_fingerprint,
                    last_snapshot_seq=candidate.seq,
                    last_verified_at_seq=int(after["last_verified_at_seq"]),
                )
            raise SnapshotPublicationError(
                "CAS update failed without a classifiable successor pointer"
            )

        cur.execute(
            """
            SELECT last_snapshot_seq, last_verified_at_seq, last_verified_at_state_version
            FROM stones WHERE stone_id = %s
            """,
            (candidate.stone_id,),
        )
        final = cur.fetchone()
        if int(final["last_snapshot_seq"]) != candidate.seq:
            raise SnapshotPublicationError("post-CAS pointer inconsistency")
        if int(final["last_verified_at_seq"]) != int(final["last_verified_at_state_version"]):
            raise SnapshotPublicationError("last_verified_* pair diverged")

        return PublishResult(
            status=PublishStatus.PUBLISHED,
            snapshot_id=sid,
            stone_id=candidate.stone_id,
            seq=candidate.seq,
            state_version=candidate.state_version,
            object_key=candidate.object_key,
            physical_fingerprint=candidate.physical_fingerprint,
            last_snapshot_seq=candidate.seq,
            last_verified_at_seq=int(final["last_verified_at_seq"]),
        )


def verify_and_publish_snapshot(
    *,
    dsn: str,
    storage: ObjectStorage,
    object_key: str,
    asset: LoadedStoneAsset,
    expected_stone_id: uuid.UUID,
    expected_seq: int,
    expected_state_version: int | None = None,
    expected_engine_version: str = PHYSICS_ENGINE_VERSION,
    use_fast_core: bool = True,
    after_stone_lock_hook: Callable[[], None] | None = None,
) -> PublishResult:
    """Verify outside TX, then CAS-publish in a dedicated short transaction."""
    candidate = verify_stored_snapshot(
        dsn=dsn,
        storage=storage,
        object_key=object_key,
        asset=asset,
        expected_stone_id=expected_stone_id,
        expected_seq=expected_seq,
        expected_state_version=expected_state_version,
        expected_engine_version=expected_engine_version,
        use_fast_core=use_fast_core,
    )
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            result = publish_verified_snapshot(
                conn,
                candidate,
                after_stone_lock_hook=after_stone_lock_hook,
            )
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
