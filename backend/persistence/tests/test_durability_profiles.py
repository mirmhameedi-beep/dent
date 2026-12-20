"""Fail-closed durability profiles: classic Postgres and Neon walproposer.

These tests use a fake SHOW connection. They never SET production knobs
on a live server. Live Neon/Railway probes are out of band.
"""
from __future__ import annotations

import pytest

from persistence.durability import (
    DurabilityError,
    assert_session_durability,
    read_session_durability,
)


class _FakeRow(dict):
    def __getitem__(self, key):  # type: ignore[override]
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _FakeCursor:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values
        self._last: str | None = None

    def fetchone(self):
        assert self._last is not None
        return (self._values[self._last],)


class FakeShowConn:
    """Minimal connection that answers ``SHOW <guc>`` from a dict."""

    def __init__(self, **gucs: str) -> None:
        self.gucs = {k.lower(): v for k, v in gucs.items()}
        self.executed: list[str] = []

    def execute(self, sql: str):
        self.executed.append(sql)
        parts = sql.strip().split()
        if len(parts) != 2 or parts[0].upper() != "SHOW":
            raise AssertionError(f"durability checks must only SHOW; got {sql!r}")
        name = parts[1].lower()
        if name not in self.gucs:
            raise AssertionError(f"unexpected SHOW {name}")
        cur = _FakeCursor(self.gucs)
        cur._last = name
        return cur


def _classic(**overrides: str) -> FakeShowConn:
    values = {
        "synchronous_commit": "on",
        "fsync": "on",
        "wal_level": "replica",
        "synchronous_standby_names": "",
    }
    values.update(overrides)
    return FakeShowConn(**values)


def _neon(**overrides: str) -> FakeShowConn:
    values = {
        "synchronous_commit": "on",
        "fsync": "off",
        "wal_level": "replica",
        "synchronous_standby_names": "walproposer",
    }
    values.update(overrides)
    return FakeShowConn(**values)


def test_classic_profile_fsync_on_passes():
    conn = _classic()
    settings = assert_session_durability(conn)
    assert settings["fsync"] == "on"
    assert settings["synchronous_commit"] == "on"
    assert all(sql.upper().startswith("SHOW ") for sql in conn.executed)


def test_classic_profile_logical_wal_passes():
    assert_session_durability(_classic(wal_level="logical"))


def test_neon_profile_fsync_off_walproposer_passes():
    conn = _neon()
    settings = assert_session_durability(conn)
    assert settings["fsync"] == "off"
    assert settings["synchronous_standby_names"] == "walproposer"


def test_neon_profile_accepts_quoted_walproposer():
    settings = assert_session_durability(
        _neon(synchronous_standby_names="'walproposer'")
    )
    assert settings["synchronous_standby_names"] == "walproposer"


def test_fsync_off_without_walproposer_fails_closed():
    with pytest.raises(DurabilityError, match="walproposer"):
        assert_session_durability(_neon(synchronous_standby_names=""))


def test_fsync_off_with_other_standby_fails_closed():
    with pytest.raises(DurabilityError, match="walproposer"):
        assert_session_durability(_neon(synchronous_standby_names="standby1"))


def test_neon_profile_still_requires_synchronous_commit_on():
    with pytest.raises(DurabilityError, match="synchronous_commit"):
        assert_session_durability(_neon(synchronous_commit="local"))


def test_classic_profile_refuses_minimal_wal():
    with pytest.raises(DurabilityError, match="wal_level"):
        assert_session_durability(_classic(wal_level="minimal"))


def test_unknown_fsync_fails_closed():
    with pytest.raises(DurabilityError, match="fsync"):
        assert_session_durability(_classic(fsync="local"))


def test_read_includes_synchronous_standby_names():
    settings = read_session_durability(_neon())
    assert "synchronous_standby_names" in settings
