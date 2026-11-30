"""Generate frozen DENT_EVENT_CHAIN_ENC_V1 golden vectors (run once, commit outputs)."""
from __future__ import annotations

import json
import struct
import uuid
from pathlib import Path

from persistence.event_chain import (
    EventChainFields,
    canonical_event_v1_bytes,
    canonical_genesis_v1_bytes,
    encode_detached_swept_p,
    event_chain_digest_hex,
    genesis_digest_hex,
)

stone = uuid.UUID("11111111-1111-4111-8111-111111111111")
principal = uuid.UUID("22222222-2222-4222-8222-222222222222")
c1 = uuid.UUID("33333333-3333-4333-8333-333333333333")
c2 = uuid.UUID("44444444-4444-4444-8444-444444444444")
c3 = uuid.UUID("55555555-5555-4555-8555-555555555555")

ASSET_BIN = "215599b8db7e3557452ec96bdc31cc1963ba03a488b6f1312b8b75e41b7c4f07"
HARD = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
PHYS = "aab34781c745876a69b47027ad1fd6778636ea7b54fb36fc753b6d516b023a20"
ENG = "stage1-physics@e415abb"

CELL = struct.pack("<I", 1) + struct.pack("<III", 0, 1, 0)


def make_event(seq: int, cuuid: uuid.UUID, k_req: int, k_eff: int, detached) -> EventChainFields:
    return EventChainFields(
        stone_id=stone,
        seq=seq,
        client_strike_uuid=cuuid,
        principal_id=principal,
        engine_version=ENG,
        asset_binary_sha256=ASSET_BIN,
        hardness_lut_sha256=HARD,
        base_state_version=seq - 1,
        next_state_version=seq,
        origin_x_fix=1,
        origin_y_fix=2,
        origin_z_fix=3,
        dir_x_fix=-1,
        dir_y_fix=0,
        dir_z_fix=0,
        k_req=k_req,
        k_eff=k_eff,
        allowance_dfix=749,
        removed_dfix=749,
        ordinary_removed_dfix=749,
        terminal_disposal_dfix=0,
        life_spent_after=k_eff if seq == 1 else (100 if seq == 2 else 1100),
        action_count_after=seq,
        mass_after_dfix=749766705152 - 749 * seq,
        completed_after=False,
        reason="accepted",
        cell_deltas=CELL,
        detached_swept_p=encode_detached_swept_p(detached),
    )


def main() -> None:
    g_bytes = canonical_genesis_v1_bytes(
        stone_id=stone,
        asset_binary_sha256=ASSET_BIN,
        hardness_lut_sha256=HARD,
        asset_physical_fingerprint=PHYS,
        engine_version_at_create=ENG,
    )
    g_hex = genesis_digest_hex(
        stone_id=stone,
        asset_binary_sha256=ASSET_BIN,
        hardness_lut_sha256=HARD,
        asset_physical_fingerprint=PHYS,
        engine_version_at_create=ENG,
    )
    e1 = make_event(1, c1, 1, 1, None)
    e2 = make_event(2, c2, 100, 100, (10, 20))
    e3 = make_event(3, c3, 1000, 1000, None)
    d1 = event_chain_digest_hex(g_hex, e1)
    d2 = event_chain_digest_hex(d1, e2)
    d3 = event_chain_digest_hex(d2, e3)
    out = {
        "encoding_version": 1,
        "inputs": {
            "stone_id": str(stone),
            "principal_id": str(principal),
            "asset_binary_sha256": ASSET_BIN,
            "hardness_lut_sha256": HARD,
            "asset_physical_fingerprint": PHYS,
            "engine_version": ENG,
            "client_strike_uuids": [str(c1), str(c2), str(c3)],
            "cell_deltas_hex": CELL.hex(),
        },
        "genesis_bytes_hex": g_bytes.hex(),
        "genesis_digest_hex": g_hex,
        "events": [
            {
                "seq": 1,
                "client_strike_uuid": str(c1),
                "detached": None,
                "body_hex": canonical_event_v1_bytes(e1).hex(),
                "digest_hex": d1,
            },
            {
                "seq": 2,
                "client_strike_uuid": str(c2),
                "detached": [10, 20],
                "body_hex": canonical_event_v1_bytes(e2).hex(),
                "digest_hex": d2,
            },
            {
                "seq": 3,
                "client_strike_uuid": str(c3),
                "detached": None,
                "body_hex": canonical_event_v1_bytes(e3).hex(),
                "digest_hex": d3,
            },
        ],
    }
    dest = Path(__file__).resolve().parent / "event_chain_vectors.json"
    dest.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(dest)
    print("genesis", g_hex)
    print("d1", d1)
    print("d2", d2)
    print("d3", d3)


if __name__ == "__main__":
    main()
