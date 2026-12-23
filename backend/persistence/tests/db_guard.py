"""The only way tests and harnesses may obtain a database.

They read ``DENT_TEST_DSN`` and nothing else. ``DENT_STAGE21_DSN`` and
``DENT_STAGING_DSN`` name application databases (on a developer machine they can
point at the live one), so they are never a fallback.

A target is accepted only when every host is loopback AND the database name ends
in ``_test``. The check parses the DSN with libpq's own parser and opens no
connection. There is deliberately no override. Messages never contain the DSN.
"""
from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping

from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict

TEST_DSN_ENV = "DENT_TEST_DSN"
APPLICATION_DSN_ENVS = ("DENT_STAGING_DSN", "DENT_STAGE21_DSN")

# libpq reads these when the DSN does not set them. Either one can redirect a
# DSN that looks local to another server.
_REDIRECTING_ENVS = ("PGHOSTADDR", "PGSERVICE")
_TEST_DB_NAME = re.compile(r"[A-Za-z0-9_]+_test")


class UnsafeTestDatabaseError(RuntimeError):
    """The configured database is not provably a local, disposable test database."""


def _refuse(why: str) -> UnsafeTestDatabaseError:
    return UnsafeTestDatabaseError(
        f"refusing to use this database for tests: {why}. {TEST_DSN_ENV} must name "
        "a loopback host and a database whose name ends in _test."
    )


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def assert_test_dsn(dsn: str, environ: Mapping[str, str] | None = None) -> str:
    """Return ``dsn`` unchanged, or raise before anything can connect to it."""
    __tracebackhide__ = True  # pytest prints a frame's arguments, and here that is the DSN
    env = os.environ if environ is None else environ
    if not dsn.strip():
        raise _refuse("the DSN is empty")
    try:
        info = conninfo_to_dict(dsn)
    except ProgrammingError:
        # The parser error can quote the DSN, so do not chain it.
        raise _refuse("the DSN cannot be parsed") from None

    if info.get("service"):
        raise _refuse("the DSN uses a connection service")
    for name in _REDIRECTING_ENVS:
        if env.get(name):
            raise _refuse(f"{name} is set and can redirect the connection")

    hosts = str(info.get("host") or "").split(",")
    if not all(_is_loopback(h) for h in hosts):
        raise _refuse("the host is missing or is not loopback")
    hostaddr = info.get("hostaddr")
    if hostaddr and not all(_is_loopback(h) for h in str(hostaddr).split(",")):
        raise _refuse("hostaddr is not loopback")
    if not _TEST_DB_NAME.fullmatch(str(info.get("dbname") or "")):
        raise _refuse("the database name does not end in _test")
    return dsn


def require_test_dsn(environ: Mapping[str, str] | None = None) -> str:
    """The validated ``DENT_TEST_DSN``. Unset is a refusal, not a fallback."""
    __tracebackhide__ = True
    env = os.environ if environ is None else environ
    dsn = env.get(TEST_DSN_ENV, "")
    if not dsn.strip():
        raise _refuse(f"{TEST_DSN_ENV} is not set")
    return assert_test_dsn(dsn, env)
