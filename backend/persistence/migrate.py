"""Apply Stage 2.1 SQL migrations against an isolated PostgreSQL database."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psycopg

_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_PSQL = Path(r"C:\Program Files\PostgreSQL\17\bin\psql.exe")


def migration_files() -> list[Path]:
    return sorted(_MIGRATIONS_DIR.glob("*.sql"))


def apply_migrations(conn: psycopg.Connection, *, dsn: str | None = None) -> list[str]:
    """Apply pending *.sql migrations in lexical order. Safe to re-run.

    Uses psql -f when available (reliable multi-statement SQL on Windows).
    """
    applied: list[str] = []
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
              version text PRIMARY KEY,
              applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        conn.commit()
        for path in migration_files():
            version = path.name
            cur.execute(
                "SELECT 1 FROM schema_migrations WHERE version = %s",
                (version,),
            )
            if cur.fetchone() is not None:
                continue
            if dsn and _PSQL.exists():
                env = os.environ.copy()
                # Prefer DSN password via connection string; psql reads it from URI.
                subprocess.run(
                    [
                        str(_PSQL),
                        dsn,
                        "-v",
                        "ON_ERROR_STOP=1",
                        "-f",
                        str(path),
                    ],
                    check=True,
                    env=env,
                    capture_output=True,
                    text=True,
                )
            else:
                # Fallback: execute whole script via psycopg pipeline of statements
                # split on semicolons at line ends (migration files are written accordingly).
                sql = path.read_text(encoding="utf-8")
                cur.execute(sql)
            cur.execute(
                "INSERT INTO schema_migrations(version) VALUES (%s) ON CONFLICT DO NOTHING",
                (version,),
            )
            conn.commit()
            applied.append(version)
    return applied
