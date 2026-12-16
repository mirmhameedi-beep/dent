"""Authoritative reconstruction via deterministic Stage 1 command replay.

Persisted cell_deltas are diagnostic/verification material only — never the
silent substitute for evaluate_strike + apply_proposal.
"""
from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg

from physics.asset import LoadedStoneAsset, load_stone_binary
from physics.state import StoneState, encode_deltas

from .contracts import PHYSICS_ENGINE_VERSION
from .event_chain import (
    EventChainFields,
    encode_detached_swept_p,
    event_chain_digest_hex,
    genesis_digest_hex,
)


class ReconstructionError(RuntimeError):
    """Raised when command replay diverges from durable history; stone must quarantine."""


def hardness_lut_sha256(asset: LoadedStoneAsset) -> str:
    return hashlib.sha256(bytes(asset.hardness_q8)).hexdigest()


def load_canonical_asset(asset_path: Path) -> LoadedStoneAsset:
    return load_stone_binary(asset_path, verify_connectivity=True)


def new_stone_state_from_asset(asset: LoadedStoneAsset) -> StoneState:
    return StoneState.from_asset(asset, verify_invariants=True)


def state_with_opening_life(
    state: StoneState,
    asset: LoadedStoneAsset,
    opening_life_spent: int,
) -> StoneState:
    """Genesis density with ``life_spent`` already at ``opening_life_spent``.

    ``opening_life_spent == 0`` returns ``state`` unchanged. A positive opening
    is the late-life baseline used by the completed-tip drill: seq, action
    count, mass, and ``completed`` stay at genesis. It does not skip events
    and it does not mark the stone completed.
    """
    opening = int(opening_life_spent)
    if opening == 0:
        return state
    if state.state_version != 0 or state.life_spent != 0 or state.action_count != 0:
        raise ReconstructionError(
            "opening life applies only to a genesis state "
            f"(version={state.state_version} life={state.life_spent} "
            f"actions={state.action_count})"
        )
    if not (0 < opening < state.L0):
        raise ReconstructionError(
            f"opening_life_spent {opening} is outside 1..L0-1"
        )
    if state.completed:
        raise ReconstructionError("opening life cannot start from a completed stone")
    return StoneState(
        density=state._density,
        hardness_q8=asset.hardness_q8,
        L0=state.L0,
        M0_dfix=state.M0_dfix,
        q_base=state.q_base,
        remainder=state.remainder,
        life_spent=opening,
        action_count=0,
        consumed_ordinary=state.consumed_ordinary,
        terminal_disposal=state.terminal_disposal,
        completed=False,
        state_version=0,
        verify_invariants=True,
        use_fast_core=state.using_fast_core,
    )


def _read_opening_life_spent(conn: psycopg.Connection, stone_id: uuid.UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT opening_life_spent FROM stones WHERE stone_id = %s",
            (stone_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise ReconstructionError(f"missing stone for opening life: {stone_id}")
    if isinstance(row, dict):
        return int(row["opening_life_spent"])
    return int(row[0])


def _row_get(row: Any, key: str, index: int):
    if isinstance(row, dict):
        return row[key]
    return row[index]


def preview_occupancy_after_proposal(state: StoneState, prop) -> tuple[int, int]:
    """Derive next occupied/iso counts from a validated proposal without mutating state.

    Occupancy is a derived cache of density; this preview is safe to persist in the
    same transaction as the accepted tip accounting update.

    evaluate_strike already classified crossings with the same rules as
    apply_proposal (`old>0 && new==0`, ISO threshold). Those signed deltas avoid
    a second Python walk over every changed cell. Proposals that did not classify
    (test injections) still walk and enforce the live-density precondition.
    """
    from physics.constants import ISO_THRESH_DFIX

    delta_occ = getattr(prop, "_delta_occ", None)
    delta_iso = getattr(prop, "_delta_iso", None)
    if delta_occ is not None and delta_iso is not None:
        return (
            int(state.occupied_count) + int(delta_occ),
            int(state.iso_count) + int(delta_iso),
        )

    dens = state.density_view
    occ = int(state.occupied_count)
    iso = int(state.iso_count)
    dp = prop._dp_arr
    dold = prop._dold_arr
    dnew = prop._dnew_arr
    for i in range(len(dp)):
        p = int(dp[i])
        old_d = int(dold[i])
        new_d = int(dnew[i])
        if dens[p] != old_d:
            raise ReconstructionError(
                f"occupancy preview precondition mismatch at p={p}"
            )
        if new_d > old_d:
            raise ReconstructionError(f"occupancy preview increases density at p={p}")
        if old_d > 0 and new_d == 0:
            occ -= 1
        if old_d >= ISO_THRESH_DFIX and new_d < ISO_THRESH_DFIX:
            iso -= 1
    return occ, iso


@dataclass(slots=True)
class ReconstructionResult:
    state: StoneState
    tip_event_chain_digest: str
    tip_physical_fingerprint: str | None
    tip_physical_fingerprint_version: int | None


_EVENT_SELECT = """
    SELECT seq, client_strike_uuid, principal_id, engine_version,
           asset_binary_sha256, hardness_lut_sha256,
           base_state_version, next_state_version,
           origin_x_fix, origin_y_fix, origin_z_fix,
           dir_x_fix, dir_y_fix, dir_z_fix,
           k_req, k_eff, allowance_dfix, removed_dfix,
           ordinary_removed_dfix, terminal_disposal_dfix,
           life_spent_after, action_count_after, mass_after_dfix,
           completed_after, reason, cell_deltas, detached_swept_p,
           event_chain_digest
    FROM strike_events
    WHERE stone_id = %s AND seq > %s AND seq <= %s
    ORDER BY seq ASC
"""

# Histories at or below this stay client-side so mid_replay_hook still runs
# after the full result is loaded and before any apply. Longer histories
# (a full L0 drill carve is L0/1000 ≈ 1e6 strikes, ~24 KiB of deltas each)
# stream from a server-side cursor. Buffering that result is tens of GiB.
# The completed-tip test does not build that history.
_STREAM_REPLAY_AFTER = 10_000


def _apply_event_rows(
    *,
    stone_id: uuid.UUID,
    state: StoneState,
    tip_digest: str,
    rows: list[Any],
    expected_engine_version: str,
) -> str:
    """Mutate ``state`` by replaying authoritative event rows; return tip digest."""
    for row in rows:
        seq = int(_row_get(row, "seq", 0))
        engine_version = str(_row_get(row, "engine_version", 3))
        if engine_version != expected_engine_version:
            raise ReconstructionError(
                f"engine version mismatch at seq={seq}: "
                f"event={engine_version!r} expected={expected_engine_version!r} "
                f"(no silent cross-version replay)"
            )

        if int(_row_get(row, "base_state_version", 6)) != state.state_version:
            raise ReconstructionError(
                f"base_state_version mismatch at seq={seq}: "
                f"event={_row_get(row, 'base_state_version', 6)} memory={state.state_version}"
            )

        origin = (
            int(_row_get(row, "origin_x_fix", 8)),
            int(_row_get(row, "origin_y_fix", 9)),
            int(_row_get(row, "origin_z_fix", 10)),
        )
        direction = (
            int(_row_get(row, "dir_x_fix", 11)),
            int(_row_get(row, "dir_y_fix", 12)),
            int(_row_get(row, "dir_z_fix", 13)),
        )
        k_req = int(_row_get(row, "k_req", 14))

        prop = state.evaluate_strike(
            origin, direction, k_req, compute_fingerprint=False
        )
        if not prop.ok:
            raise ReconstructionError(
                f"command replay rejected at seq={seq}: {prop.reason}/{prop.detail}"
            )

        checks = [
            (prop.k_req, k_req, "k_req"),
            (prop.k_eff, int(_row_get(row, "k_eff", 15)), "k_eff"),
            (prop.allowance_dfix, int(_row_get(row, "allowance_dfix", 16)), "allowance"),
            (prop.removed_dfix, int(_row_get(row, "removed_dfix", 17)), "removed"),
            (
                prop.ordinary_removed_dfix,
                int(_row_get(row, "ordinary_removed_dfix", 18)),
                "ordinary",
            ),
            (
                prop.terminal_disposal_dfix,
                int(_row_get(row, "terminal_disposal_dfix", 19)),
                "terminal",
            ),
            (prop.next_life_spent, int(_row_get(row, "life_spent_after", 20)), "life"),
            (prop.next_action_count, int(_row_get(row, "action_count_after", 21)), "action"),
            (
                state.mass_dfix - prop.removed_dfix,
                int(_row_get(row, "mass_after_dfix", 22)),
                "mass_after",
            ),
            (prop.next_completed, bool(_row_get(row, "completed_after", 23)), "completed"),
            (prop.reason, str(_row_get(row, "reason", 24)), "reason"),
            (prop.next_state_version, int(_row_get(row, "next_state_version", 7)), "next_sv"),
        ]
        for got, want, label in checks:
            if got != want:
                raise ReconstructionError(
                    f"replay accounting mismatch at seq={seq} field={label}: {got!r} != {want!r}"
                )

        cell_blob = encode_deltas(prop)
        persisted_cells = bytes(_row_get(row, "cell_deltas", 25))
        if cell_blob != persisted_cells:
            raise ReconstructionError(
                f"replay cell_deltas mismatch at seq={seq} "
                f"(diagnostic persisted deltas disagree with command replay)"
            )

        detached_blob = encode_detached_swept_p(prop.detached_swept_p or None)
        persisted_detached = _row_get(row, "detached_swept_p", 26)
        persisted_detached_b = (
            None if persisted_detached is None else bytes(persisted_detached)
        )
        if detached_blob != persisted_detached_b:
            if not (
                (detached_blob in (None, b""))
                and (persisted_detached_b in (None, b""))
            ):
                raise ReconstructionError(
                    f"replay detached_swept_p mismatch at seq={seq}"
                )

        fields = EventChainFields(
            stone_id=stone_id,
            seq=seq,
            client_strike_uuid=_row_get(row, "client_strike_uuid", 1),
            principal_id=_row_get(row, "principal_id", 2),
            engine_version=engine_version,
            asset_binary_sha256=str(_row_get(row, "asset_binary_sha256", 4)),
            hardness_lut_sha256=str(_row_get(row, "hardness_lut_sha256", 5)),
            base_state_version=int(_row_get(row, "base_state_version", 6)),
            next_state_version=int(_row_get(row, "next_state_version", 7)),
            origin_x_fix=origin[0],
            origin_y_fix=origin[1],
            origin_z_fix=origin[2],
            dir_x_fix=direction[0],
            dir_y_fix=direction[1],
            dir_z_fix=direction[2],
            k_req=prop.k_req,
            k_eff=prop.k_eff,
            allowance_dfix=prop.allowance_dfix,
            removed_dfix=prop.removed_dfix,
            ordinary_removed_dfix=prop.ordinary_removed_dfix,
            terminal_disposal_dfix=prop.terminal_disposal_dfix,
            life_spent_after=prop.next_life_spent,
            action_count_after=prop.next_action_count,
            mass_after_dfix=state.mass_dfix - prop.removed_dfix,
            completed_after=prop.next_completed,
            reason=prop.reason,
            cell_deltas=cell_blob,
            detached_swept_p=detached_blob,
        )
        tip_digest = event_chain_digest_hex(tip_digest, fields)
        persisted_digest = str(_row_get(row, "event_chain_digest", 27))
        if tip_digest != persisted_digest:
            raise ReconstructionError(
                f"event-chain digest mismatch at seq={seq}"
            )

        state.apply_proposal(prop)
        if state.state_version != seq:
            raise ReconstructionError(
                f"state_version desync after apply: {state.state_version} != {seq}"
            )
    return tip_digest


def replay_events_after(
    conn: psycopg.Connection,
    *,
    stone_id: uuid.UUID,
    state: StoneState,
    baseline_event_chain_digest: str,
    target_seq: int,
    expected_engine_version: str = PHYSICS_ENGINE_VERSION,
    compute_tip_fingerprint: bool = False,
    mid_replay_hook: Callable[[], None] | None = None,
) -> ReconstructionResult:
    """Replay accepted events from ``state.state_version + 1`` through ``target_seq``.

    ``state`` is mutated in place and must already match authoritative history at
    its current ``state_version`` (snapshot load or prior reconstruction).

    ``mid_replay_hook`` is test-only coordination after events are loaded and
    before they are applied. Default ``None`` is a no-op in production.
    Histories longer than ``_STREAM_REPLAY_AFTER`` skip the hook path and
    stream rows. The hook is not used for those histories.
    """
    baseline_seq = int(state.state_version)
    if target_seq < baseline_seq:
        raise ValueError(
            f"target_seq ({target_seq}) < baseline state_version ({baseline_seq})"
        )
    if target_seq == baseline_seq:
        tip_fp = tip_ver = None
        if compute_tip_fingerprint:
            tip_fp, tip_ver = state.physical_fingerprint_with_version()
        return ReconstructionResult(
            state, baseline_event_chain_digest, tip_fp, tip_ver
        )

    expected_rows = target_seq - baseline_seq
    params = (stone_id, baseline_seq, target_seq)
    if mid_replay_hook is not None or expected_rows <= _STREAM_REPLAY_AFTER:
        with conn.cursor() as cur:
            cur.execute(_EVENT_SELECT, params)
            rows = cur.fetchall()
        if len(rows) != expected_rows:
            raise ReconstructionError(
                f"missing events after seq={baseline_seq}: "
                f"got {len(rows)} rows, want {expected_rows}"
            )
        if mid_replay_hook is not None:
            mid_replay_hook()
        tip_digest = _apply_event_rows(
            stone_id=stone_id,
            state=state,
            tip_digest=baseline_event_chain_digest,
            rows=rows,
            expected_engine_version=expected_engine_version,
        )
    else:
        if conn.autocommit:
            raise ReconstructionError(
                "long replay needs autocommit=False so strike_events can stream"
            )
        seen = 0
        cname = f"dent_replay_{uuid.uuid4().hex[:12]}"
        with conn.cursor(name=cname) as cur:
            cur.itersize = 4
            cur.execute(_EVENT_SELECT, params)

            def _rows():
                nonlocal seen
                for row in cur:
                    seen += 1
                    yield row

            tip_digest = _apply_event_rows(
                stone_id=stone_id,
                state=state,
                tip_digest=baseline_event_chain_digest,
                rows=_rows(),
                expected_engine_version=expected_engine_version,
            )
        if seen != expected_rows:
            raise ReconstructionError(
                f"missing events after seq={baseline_seq}: "
                f"got {seen} rows, want {expected_rows}"
            )

    if state.state_version != target_seq:
        raise ReconstructionError(
            f"reconstruction incomplete: got {state.state_version}, want {target_seq}"
        )

    tip_fp = tip_ver = None
    if compute_tip_fingerprint:
        tip_fp, tip_ver = state.physical_fingerprint_with_version()
    return ReconstructionResult(state, tip_digest, tip_fp, tip_ver)


def reconstruct_to_seq(
    conn: psycopg.Connection,
    *,
    stone_id: uuid.UUID,
    asset: LoadedStoneAsset,
    target_seq: int,
    expected_engine_version: str = PHYSICS_ENGINE_VERSION,
    asset_binary_sha256: str | None = None,
    hardness_sha256: str | None = None,
    compute_tip_fingerprint: bool = False,
) -> ReconstructionResult:
    """Replay accepted commands through Stage 1 physics up to target_seq inclusive.

    target_seq == 0 → genesis state only.

    ``stones.opening_life_spent`` (default 0) is applied to that genesis state
    before any event. Non-zero is the late-life baseline for the completed-tip
    drill. Events are still replayed; a baseline that disagrees with them fails
    closed. Production stones stay at 0.
    """
    if target_seq < 0:
        raise ValueError("target_seq must be >= 0")

    asset_bin = asset_binary_sha256 or asset.binary_file_sha256
    hard_sha = hardness_sha256 or hardness_lut_sha256(asset)
    opening = _read_opening_life_spent(conn, stone_id)
    state = state_with_opening_life(
        new_stone_state_from_asset(asset), asset, opening
    )
    tip_digest = genesis_digest_hex(
        stone_id=stone_id,
        asset_binary_sha256=asset_bin,
        hardness_lut_sha256=hard_sha,
        asset_physical_fingerprint=asset.physical_fingerprint,
        engine_version_at_create=expected_engine_version,
    )

    return replay_events_after(
        conn,
        stone_id=stone_id,
        state=state,
        baseline_event_chain_digest=tip_digest,
        target_seq=target_seq,
        expected_engine_version=expected_engine_version,
        compute_tip_fingerprint=compute_tip_fingerprint,
    )
