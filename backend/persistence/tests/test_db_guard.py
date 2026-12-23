"""Tests and harnesses must not be able to reach a database worth keeping.

The entry-point tests run the real fixtures and scripts in a child process where
every PostgreSQL connect and every process launch is replaced by a trap that
records the attempt and raises. Nothing here opens a connection.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from persistence.tests.db_guard import (
    APPLICATION_DSN_ENVS,
    TEST_DSN_ENV,
    UnsafeTestDatabaseError,
    assert_test_dsn,
    require_test_dsn,
)

_BACKEND = Path(__file__).resolve().parents[2]
_REPO = _BACKEND.parent

SAFE = "postgresql://u:pw-secret@127.0.0.1:5432/dent_test"
NEON = "postgresql://u:pw-secret@ep-example-123.us-east-1.aws.neon.tech/neondb?sslmode=require"
NEON_TEST_NAME = "postgresql://u:pw-secret@ep-example-123.us-east-1.aws.neon.tech/dent_test"
REMOTE = "postgresql://u:pw-secret@203.0.113.10:5432/dent_test"
DENT_STAGE21 = "postgresql://u:pw-secret@127.0.0.1:5432/dent_stage21"


@pytest.mark.parametrize(
    "dsn",
    [
        SAFE,
        "postgresql://u@localhost/dent_test",
        "postgresql://u@[::1]:5432/dent_test",
        "host=127.0.0.1 port=5432 dbname=dent_ci_test user=u",
        "postgresql://u@127.0.0.1/dent_test?options=-c%20search_path%3Dx",
    ],
)
def test_accepts_only_local_test_databases(dsn):
    assert assert_test_dsn(dsn, {}) == dsn


@pytest.mark.parametrize(
    "dsn",
    [
        NEON,
        NEON_TEST_NAME,
        REMOTE,
        DENT_STAGE21,
        "",
        "   ",
        "not a dsn",
        "postgresql://u@db.internal/dent_test",
        "postgresql://u@0.0.0.0/dent_test",
        "postgresql://u@127.0.0.1.example.com/dent_test",
        "postgresql://u@localhost.example.com/dent_test",
        # missing parts fall back to libpq defaults, so they are not provable
        "postgresql:///dent_test",
        "dbname=dent_test",
        "postgresql://u@127.0.0.1",
        "postgresql://u@127.0.0.1/",
        # name must END in _test
        "postgresql://u@127.0.0.1/dent_test_live",
        "postgresql://u@127.0.0.1/denttest",
        "postgresql://u@127.0.0.1/_test",
        # ways to look local and connect elsewhere
        "postgresql://u@127.0.0.1/dent_test?host=ep-example-123.neon.tech",
        "postgresql://u@127.0.0.1/dent_test?hostaddr=203.0.113.10",
        "postgresql://u@127.0.0.1/dent_test?dbname=neondb",
        "postgresql://u@127.0.0.1,203.0.113.10/dent_test",
        "host=127.0.0.1 dbname=dent_test service=live",
    ],
)
def test_refuses_everything_else(dsn):
    with pytest.raises(UnsafeTestDatabaseError) as caught:
        assert_test_dsn(dsn, {})
    assert "pw-secret" not in str(caught.value)


@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE"])
def test_refuses_when_libpq_environment_can_redirect(name):
    with pytest.raises(UnsafeTestDatabaseError):
        assert_test_dsn(SAFE, {name: "203.0.113.10"})


@pytest.mark.parametrize("name", APPLICATION_DSN_ENVS)
def test_never_falls_back_to_an_application_dsn(name):
    # Even a target that would be accepted is not picked up from these names.
    with pytest.raises(UnsafeTestDatabaseError, match="DENT_TEST_DSN is not set"):
        require_test_dsn({name: SAFE})


# --- every entry point refuses before it connects -------------------------------

_TRAP = r"""
import multiprocessing.process, os, subprocess, sys
import psycopg

attempts = sys.argv[1]
def trap(kind):
    def _trap(*args, **kwargs):
        with open(attempts, "a", encoding="utf-8") as f:
            f.write(kind + "\n")
        raise RuntimeError("TRAPPED " + kind)
    return _trap

psycopg.connect = trap("connect")
psycopg.Connection.connect = trap("connect")
subprocess.Popen = trap("popen")
multiprocessing.process.BaseProcess.start = trap("process")
"""

_RUN_PYTEST = _TRAP + r"""
import pytest
sys.exit(pytest.main(["-o", "addopts=", "-p", "no:cacheprovider", "-q", "-rA", *sys.argv[2:]]))
"""

_RUN_SCRIPTS = _TRAP + r"""
import json, runpy
seen = {}
for path in sys.argv[2:]:
    sys.argv = [path, attempts + ".out"]
    try:
        runpy.run_path(path, run_name="__main__")
        seen[path] = "completed"
    except BaseException as exc:
        seen[path] = type(exc).__name__
print("RESULT " + json.dumps(seen))
"""

_NODES = [
    "persistence/tests/test_schema.py",
    "tests/test_staging_api_durable.py",
    "tests/test_staging_wall.py::test_durable_accepted_strike_appears_on_wall",
]
_SCRIPTS = [
    "web-preview/tools/durable_e2e.py",
    "research/w5_concurrent_profile.py",
    "research/w6_concurrent_reliability.py",
    "research/w6_load_profile.py",
    "research/launch_slo_tail_monitor.py",
    "research/launch_slo_tail_pg_observe.py",
]
_UNSAFE_ENVS = {
    "neon": {TEST_DSN_ENV: NEON},
    "remote": {TEST_DSN_ENV: REMOTE},
    "dent_stage21": {TEST_DSN_ENV: DENT_STAGE21},
    "unset_with_live_application_dsns": {
        "DENT_STAGE21_DSN": NEON,
        "DENT_STAGING_DSN": NEON,
    },
}


def _child(code: str, args: list[str], env: dict[str, str], attempts: Path):
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in (TEST_DSN_ENV, *APPLICATION_DSN_ENVS) and not k.startswith("PYTEST_")
    }
    done = subprocess.run(
        [sys.executable, "-c", code, str(attempts), *args],
        cwd=_BACKEND,
        env={**base, "PYTHONPATH": str(_BACKEND), **env},
        capture_output=True,
        text=True,
        timeout=180,
    )
    tried = attempts.read_text(encoding="utf-8").split() if attempts.exists() else []
    return done, tried


@pytest.mark.parametrize("case", _UNSAFE_ENVS)
def test_database_fixtures_fail_without_connecting(case, tmp_path):
    done, tried = _child(_RUN_PYTEST, _NODES, _UNSAFE_ENVS[case], tmp_path / "attempts")
    out = done.stdout + done.stderr
    assert tried == [], out
    assert done.returncode == 1, out
    summary = out.strip().splitlines()[-1]
    # Every selected test errors: a refusal is neither a pass nor a skip.
    assert re.search(r"\b\d+ errors?\b", summary), out
    assert not re.search(r"passed|skipped", summary), out
    assert "UnsafeTestDatabaseError" in out
    assert "pw-secret" not in out


@pytest.mark.parametrize("case", _UNSAFE_ENVS)
def test_harnesses_fail_without_connecting_or_launching(case, tmp_path):
    scripts = [str(_REPO / s) for s in _SCRIPTS]
    done, tried = _child(_RUN_SCRIPTS, scripts, _UNSAFE_ENVS[case], tmp_path / "attempts")
    out = done.stdout + done.stderr
    assert tried == [], out
    result = json.loads(out.split("RESULT ", 1)[1].splitlines()[0])
    assert result == {s: "UnsafeTestDatabaseError" for s in scripts}
    assert "pw-secret" not in out


def test_the_trap_sees_a_permitted_target(tmp_path):
    """Control: with an accepted DSN the same children do reach the trap."""
    env = {TEST_DSN_ENV: SAFE}
    done, tried = _child(_RUN_PYTEST, _NODES, env, tmp_path / "fixtures")
    assert tried and set(tried) == {"connect"}, done.stdout + done.stderr
    for script in _SCRIPTS:
        attempts = tmp_path / Path(script).stem
        done, tried = _child(_RUN_SCRIPTS, [str(_REPO / script)], env, attempts)
        assert tried, script + done.stdout + done.stderr
