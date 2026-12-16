"""Persist shared display marks across staging process restart.

Durable mode: one Postgres tip row per stone (`staging_display_marks`).
Memory mode: optional JSON file under DENT_STAGING_MARKS_DIR (or system temp).

Public API responses stay {x,y,z,rd}; persisted records may also keep `str` for
same-spot upgrades after reload.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from staging_marks import MAX_MARKS


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS staging_display_marks (
  stone_id UUID PRIMARY KEY,
  marks_json JSONB NOT NULL DEFAULT '[]'::jsonb,
  state_version INTEGER NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


@dataclass(frozen=True)
class MarkTip:
    marks: list[dict[str, float]]
    state_version: int


class MarkStore(Protocol):
    def load(self, stone_id: uuid.UUID) -> MarkTip | None: ...

    def save(self, stone_id: uuid.UUID, tip: MarkTip) -> None: ...

    def clear(self, stone_id: uuid.UUID) -> None: ...


def _sanitize_records(raw: Any) -> list[dict[str, float]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            rec = {
                "x": float(item["x"]),
                "y": float(item["y"]),
                "z": float(item["z"]),
                "rd": float(item["rd"]),
            }
            if "str" in item and item["str"] is not None:
                rec["str"] = float(item["str"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append(rec)
        if len(out) >= MAX_MARKS:
            break
    return out


def ensure_postgres_schema(conn: Any) -> None:
    """Preview-grade bootstrap: CREATE IF NOT EXISTS (safe to re-run)."""
    with conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)
    conn.commit()


class PostgresMarkStore:
    """One JSON tip row per stone_id in the durable staging DB."""

    def __init__(self, connection_factory: Any) -> None:
        # connection_factory() -> context manager yielding a psycopg connection
        self._connection = connection_factory

    def load(self, stone_id: uuid.UUID) -> MarkTip | None:
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT marks_json, state_version
                    FROM staging_display_marks
                    WHERE stone_id = %s
                    """,
                    (stone_id,),
                )
                row = cur.fetchone()
        if row is None:
            return None
        marks_raw = row["marks_json"] if isinstance(row, dict) else row[0]
        version_raw = row["state_version"] if isinstance(row, dict) else row[1]
        if isinstance(marks_raw, str):
            try:
                marks_raw = json.loads(marks_raw)
            except json.JSONDecodeError:
                marks_raw = []
        return MarkTip(
            marks=_sanitize_records(marks_raw),
            state_version=int(version_raw or 0),
        )

    def save(self, stone_id: uuid.UUID, tip: MarkTip) -> None:
        payload = json.dumps(_sanitize_records(tip.marks))
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO staging_display_marks (stone_id, marks_json, state_version, updated_at)
                    VALUES (%s, %s::jsonb, %s, now())
                    ON CONFLICT (stone_id) DO UPDATE SET
                      marks_json = EXCLUDED.marks_json,
                      state_version = EXCLUDED.state_version,
                      updated_at = now()
                    """,
                    (stone_id, payload, int(tip.state_version)),
                )
            conn.commit()

    def clear(self, stone_id: uuid.UUID) -> None:
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM staging_display_marks WHERE stone_id = %s",
                    (stone_id,),
                )
            conn.commit()


def default_marks_dir() -> Path:
    override = os.environ.get("DENT_STAGING_MARKS_DIR", "").strip()
    if override:
        return Path(override)
    return Path(tempfile.gettempdir()) / "dent_staging_marks"


class FileMarkStore:
    """JSON file tip keyed by stone id (memory-mode restart aid)."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = Path(root) if root is not None else default_marks_dir()
        self._lock = threading.Lock()

    def _path(self, stone_id: uuid.UUID) -> Path:
        return self._root / f"{stone_id}.json"

    def load(self, stone_id: uuid.UUID) -> MarkTip | None:
        path = self._path(stone_id)
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        return MarkTip(
            marks=_sanitize_records(raw.get("marks")),
            state_version=int(raw.get("state_version") or 0),
        )

    def save(self, stone_id: uuid.UUID, tip: MarkTip) -> None:
        path = self._path(stone_id)
        body = {
            "stone_id": str(stone_id),
            "state_version": int(tip.state_version),
            "marks": _sanitize_records(tip.marks),
        }
        text = json.dumps(body, separators=(",", ":"))
        with self._lock:
            self._root.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)

    def clear(self, stone_id: uuid.UUID) -> None:
        path = self._path(stone_id)
        with self._lock:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            for leftover in (path.with_suffix(".tmp"),):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass
