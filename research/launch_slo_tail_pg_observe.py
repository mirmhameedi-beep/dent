"""Turn on PostgreSQL observability for a launch-slo DIAGNOSTIC run.

Logging and timing only: no checkpoint, WAL, fsync or commit setting is touched.
Never run this inside the gate job.
"""
import os

import psycopg

DEFAULT_DSN = "postgresql://dent_stage21:dent_stage21_local_only@127.0.0.1:5432/dent_stage21"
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

with psycopg.connect(os.environ.get("DENT_STAGE21_DSN", DEFAULT_DSN), autocommit=True) as conn:
    conn.execute("LOAD 'auto_explain'")
    for name, value in SETTINGS.items():
        conn.execute(f"ALTER SYSTEM SET {name} = '{value}'")
    conn.execute("SELECT pg_reload_conf()")