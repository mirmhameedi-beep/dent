"""Schema / migration / constraint tests against real PostgreSQL."""
from __future__ import annotations

import uuid

import psycopg
import pytest

from persistence.migrate import apply_migrations


def test_migrations_idempotent(migrated_db: str):
    with psycopg.connect(migrated_db) as conn:
        first = apply_migrations(conn, dsn=migrated_db)
        second = apply_migrations(conn, dsn=migrated_db)
    assert first == [] or isinstance(first, list)
    assert second == []


def test_required_tables_exist(clean_db: str):
    with psycopg.connect(clean_db) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_name IN (
                    'stones','strike_events','strike_idempotency',
                    'stone_snapshots','schema_migrations',
                    'wall_contributors','wall_strike_contributors'
                  )
                ORDER BY 1
                """
            )
            names = {r[0] for r in cur.fetchall()}
    assert {
        "schema_migrations",
        "stone_snapshots",
        "stones",
        "strike_events",
        "strike_idempotency",
        "wall_contributors",
        "wall_strike_contributors",
    }.issubset(names)


def test_mass_conservation_check(clean_db: str, asset):
    stone_id = uuid.uuid4()
    with psycopg.connect(clean_db) as conn:
        with conn.cursor() as cur:
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    INSERT INTO stones (
                      stone_id, engine_version, asset_id, asset_format_version,
                      asset_binary_sha256, asset_payload_sha256, asset_physical_fingerprint,
                      hardness_lut_sha256, seq, state_version,
                      "L0", "M0_dfix", q_base, remainder_dfix,
                      life_spent, action_count, mass_dfix,
                      consumed_ordinary_dfix, terminal_disposal_dfix,
                      occupied_count, iso_count, completed,
                      event_chain_digest, last_verified_physical_fingerprint,
                      last_verified_at_seq, last_verified_at_state_version
                    ) VALUES (
                      %s,'t','a',1,
                      %s,%s,%s,
                      %s,0,0,
                      %s,%s,%s,%s,
                      0,0,%s,
                      1,0,
                      1,0,false,
                      %s,%s,0,0
                    )
                    """,
                    (
                        stone_id,
                        asset.binary_file_sha256,
                        asset.payload_sha256,
                        asset.physical_fingerprint,
                        "b" * 64,
                        asset.L0,
                        asset.M0_dfix,
                        asset.q_base_dfix,
                        asset.remainder_dfix,
                        asset.M0_dfix,  # mass ok but consumed=1 breaks conservation
                        "c" * 64,
                        asset.physical_fingerprint,
                    ),
                )
        conn.rollback()


def test_seq_equals_state_version(clean_db: str, asset):
    stone_id = uuid.uuid4()
    with psycopg.connect(clean_db) as conn:
        with conn.cursor() as cur:
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    INSERT INTO stones (
                      stone_id, engine_version, asset_id, asset_format_version,
                      asset_binary_sha256, asset_payload_sha256, asset_physical_fingerprint,
                      hardness_lut_sha256, seq, state_version,
                      "L0", "M0_dfix", q_base, remainder_dfix,
                      life_spent, action_count, mass_dfix,
                      consumed_ordinary_dfix, terminal_disposal_dfix,
                      occupied_count, iso_count, completed,
                      event_chain_digest, last_verified_physical_fingerprint,
                      last_verified_at_seq, last_verified_at_state_version
                    ) VALUES (
                      %s,'t','a',1,
                      %s,%s,%s,
                      %s,1,0,
                      %s,%s,%s,%s,
                      0,0,%s,
                      0,0,
                      1,0,false,
                      %s,%s,0,0
                    )
                    """,
                    (
                        stone_id,
                        asset.binary_file_sha256,
                        asset.payload_sha256,
                        asset.physical_fingerprint,
                        "b" * 64,
                        asset.L0,
                        asset.M0_dfix,
                        asset.q_base_dfix,
                        asset.remainder_dfix,
                        asset.M0_dfix,
                        "c" * 64,
                        asset.physical_fingerprint,
                    ),
                )
        conn.rollback()
