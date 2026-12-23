"""Turn on PostgreSQL observability for a launch-slo DIAGNOSTIC run.

Logging and timing only: no checkpoint, WAL, fsync or commit setting is touched.
Never run this inside the gate job. It changes server settings, so it only accepts
``DENT_TEST_DSN`` naming a local ``*_test`` database.
"""
import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from persistence.tests.db_guard import require_test_dsn  # noqa: E402

SETTINGS = {
    "log_checkpoints": "on",
    "log_autovacuum_min_duration": "0",
    "log_lock_waits": "on",
    "log_min_duration_statement": "10",
    "log_line_prefix": "%n [%p] %b ",
    "track_io_timing": "on",
    "track_wal_io_timing": "on",
    "session_preload_libraries": "auto_explain",
    "auto_explain.log_min_duration": "10",
    "auto_explain.log_analyze": "on",
    "auto_explain.log_buffers": "on",
    "auto_explain.log_wal": "on",
}

with psycopg.connect(require_test_dsn(), autocommit=True) as conn:
    conn.execute("LOAD 'auto_explain'")
    for name, value in SETTINGS.items():
        conn.execute(f"ALTER SYSTEM SET {name} = '{value}'")
    conn.execute("SELECT pg_reload_conf()")