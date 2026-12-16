"""Frozen DENT_EVENT_CHAIN_ENC_V1 vector tests (no PostgreSQL required)."""
from __future__ import annotations

import json
import struct
import sys
from dataclasses import replace
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from persistence.event_chain import (
    EventChainFields,
    canonical_event_v1_bytes,
    canonical_genesis_v1_bytes,
    encode_detached_swept_p,
    event_chain_digest_hex,
    genesis_digest_hex,
)

VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "event_chain_vectors.json").read_text(
        encoding="utf-8"
    )
)


def test_frozen_genesis_bytes_and_digest():
    inp = VECTORS["inputs"]
    got_bytes = canonical_genesis_v1_bytes(
        stone_id=inp["stone_id"],
        asset_binary_sha256=inp["asset_binary_sha256"],
        hardness_lut_sha256=inp["hardness_lut_sha256"],
        asset_physical_fingerprint=inp["asset_physical_fingerprint"],
        engine_version_at_create=inp["engine_version"],
    )
    assert got_bytes.hex() == VECTORS["genesis_bytes_hex"]
    assert (
        genesis_digest_hex(
            stone_id=inp["stone_id"],
            asset_binary_sha256=inp["asset_binary_sha256"],
            hardness_lut_sha256=inp["hardness_lut_sha256"],
            asset_physical_fingerprint=inp["asset_physical_fingerprint"],
            engine_version_at_create=inp["engine_version"],
        )
        == VECTORS["genesis_digest_hex"]
    )


def test_frozen_chained_event_digests_and_bodies():
    inp = VECTORS["inputs"]
    cell = bytes.fromhex(inp["cell_deltas_hex"])
    prev = VECTORS["genesis_digest_hex"]
    for ev, k in zip(VECTORS["events"], (1, 100, 1000)):
        fields = EventChainFields(
            stone_id=inp["stone_id"],
            seq=ev["seq"],
            client_strike_uuid=ev["client_strike_uuid"],
            principal_id=inp["principal_id"],
            engine_version=inp["engine_version"],
            asset_binary_sha256=inp["asset_binary_sha256"],
            hardness_lut_sha256=inp["hardness_lut_sha256"],
            base_state_version=ev["seq"] - 1,
            next_state_version=ev["seq"],
            origin_x_fix=1,
            origin_y_fix=2,
            origin_z_fix=3,
            dir_x_fix=-1,
            dir_y_fix=0,
            dir_z_fix=0,
            k_req=k,
            k_eff=k,
            allowance_dfix=749,
            removed_dfix=749,
            ordinary_removed_dfix=749,
            terminal_disposal_dfix=0,
            life_spent_after=k if ev["seq"] == 1 else (100 if ev["seq"] == 2 else 1100),
            action_count_after=ev["seq"],
            mass_after_dfix=749766705152 - 749 * ev["seq"],
            completed_after=False,
            reason="accepted",
            cell_deltas=cell,
            detached_swept_p=encode_detached_swept_p(
                tuple(ev["detached"]) if ev["detached"] is not None else None
            ),
        )
        body = canonical_event_v1_bytes(fields)
        assert body.hex() == ev["body_hex"]
        digest = event_chain_digest_hex(prev, fields)
        assert digest == ev["digest_hex"]
        prev = digest


def test_null_detached_encodes_as_zero_length_payload():
    # Trailing uint32 length 0 present in body for NULL detached
    body = bytes.fromhex(VECTORS["events"][0]["body_hex"])
    assert body.endswith(struct.pack("<I", 0))


def test_altered_event_changes_digest():
    inp = VECTORS["inputs"]
    cell = bytes.fromhex(inp["cell_deltas_hex"])
    fields = EventChainFields(
        stone_id=inp["stone_id"],
        seq=1,
        client_strike_uuid=inp["client_strike_uuids"][0],
        principal_id=inp["principal_id"],
        engine_version=inp["engine_version"],
        asset_binary_sha256=inp["asset_binary_sha256"],
        hardness_lut_sha256=inp["hardness_lut_sha256"],
        base_state_version=0,
        next_state_version=1,
        origin_x_fix=1,
        origin_y_fix=2,
        origin_z_fix=3,
        dir_x_fix=-1,
        dir_y_fix=0,
        dir_z_fix=0,
        k_req=1,
        k_eff=1,
        allowance_dfix=749,
        removed_dfix=749,
        ordinary_removed_dfix=749,
        terminal_disposal_dfix=0,
        life_spent_after=1,
        action_count_after=1,
        mass_after_dfix=749766705152 - 749,
        completed_after=False,
        reason="accepted",
        cell_deltas=cell,
        detached_swept_p=None,
    )
    good = event_chain_digest_hex(VECTORS["genesis_digest_hex"], fields)
    bad_fields = replace(fields, removed_dfix=750)
    bad = event_chain_digest_hex(VECTORS["genesis_digest_hex"], bad_fields)
    assert good != bad
