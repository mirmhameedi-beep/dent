"""Production / cutover deployment contracts (fail-closed).

Wave 4–5 cutover prep/lock-in codified the env contracts production uses at
traffic flip — durable PostgreSQL settings and S3 object storage — while
refusing a truthy ``DENT_CUTOVER_AUTHORISED``.

Wave 7 authorises a deliberate production flip: ``DENT_CUTOVER_AUTHORISED``
may be truthy **only** when ``DENT_DEPLOYMENT_MODE=production`` and the S3 +
DSN durability contracts already hold. Prep / rock-preview modes still refuse
a truthy flag so preview workers cannot declare production cutover.

``DENT_DEPLOYMENT_MODE``:

- unset / ``development`` / ``test`` — library defaults (in-memory object
  storage allowed for unit tests).
- ``prep`` / ``cutover-prep`` / ``workers-prep`` — non-production worker
  services (rock-preview). Object storage must be explicit; memory only with
  ``DENT_OBJECT_STORAGE_ALLOW_MEMORY=1``. DSN durability is verified when a
  DSN is supplied. Truthy cutover flag is refused.
- ``production`` / ``prod`` — live cutover target. Object storage defaults
  to requiring ``s3`` (unset is refused). Memory is never allowed. DSN must
  pass ``durability.assert_session_durability`` (synchronous_commit=on,
  wal_level replica|logical; fsync=on **or** Neon fsync=off with
  synchronous_standby_names=walproposer). Truthy ``DENT_CUTOVER_AUTHORISED``
  is accepted only after those contracts pass.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import psycopg

from .durability import (
    ALLOWED_WAL_LEVELS,
    REQUIRED_FSYNC,
    REQUIRED_SYNCHRONOUS_COMMIT,
    DurabilityError,
    assert_session_durability,
    configure_durable_connection,
)
from .object_storage import ObjectStorage
from .object_storage_config import (
    ObjectStorageConfigError,
    S3ObjectStorageSettings,
    build_object_storage,
    build_worker_object_storage,
    resolve_object_storage_backend,
)

ENV_DEPLOYMENT_MODE = "DENT_DEPLOYMENT_MODE"
ENV_CUTOVER_AUTHORISED = "DENT_CUTOVER_AUTHORISED"

PRODUCTION_MODES = frozenset({"production", "prod"})
PREP_MODES = frozenset({"prep", "cutover-prep", "workers-prep"})
DEVELOPMENT_MODES = frozenset({"", "development", "dev", "test"})

# Truthy values that claim traffic cutover is authorised (Wave 7 deliberate flip).
_CUTOVER_TRUTHY = frozenset({"1", "true", "yes", "on", "authorised", "authorized"})
_CUTOVER_FALSY = frozenset({"", "0", "false", "no", "off", "unset"})


class ProductionEnvError(RuntimeError):
    """Deployment mode or production contract is unsafe / incomplete."""


def parse_cutover_authorised(environ: Mapping[str, str]) -> bool | None:
    """Return True/False for recognised values, or None when unset.

    Unrecognised values raise ``ProductionEnvError`` (fail closed).
    """
    raw = environ.get(ENV_CUTOVER_AUTHORISED)
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in _CUTOVER_FALSY:
        return False
    if value in _CUTOVER_TRUTHY:
        return True
    raise ProductionEnvError(
        f"{ENV_CUTOVER_AUTHORISED}={raw!r} is not a recognised value. "
        "Use unset/false during lock-in / prep, or a truthy value "
        f"({', '.join(sorted(_CUTOVER_TRUTHY))}) only for a deliberate "
        "production traffic flip after S3 + DSN durability prechecks."
    )


def assert_cutover_not_authorised(environ: Mapping[str, str]) -> None:
    """Fail closed if ``DENT_CUTOVER_AUTHORISED`` claims traffic flip.

    Used by prep / lock-in paths that must never run under an authorised
    cutover flag (rock-preview workers, Wave 5 lock-in). Wave 7 production
    flip uses ``assert_deployment_ready`` / ``assert_cutover_authorisation``
    instead of this helper.
    """
    flag = parse_cutover_authorised(environ)
    if flag is True:
        raw = environ.get(ENV_CUTOVER_AUTHORISED)
        raise ProductionEnvError(
            f"{ENV_CUTOVER_AUTHORISED}={raw!r} is refused on this path. "
            "Prep / lock-in / rock-preview workers must keep "
            f"{ENV_CUTOVER_AUTHORISED}=false (or unset). A truthy value is "
            "only valid on the production cutover path after deliberate "
            "URL/traffic flip prechecks."
        )


def assert_cutover_authorisation(
    environ: Mapping[str, str],
    *,
    deployment_mode: str,
) -> bool:
    """Validate cutover flag against deployment mode; return authorised bool.

    - unset / false → False (safe default; lock-in / pre-flip).
    - truthy → only when ``deployment_mode == \"production\"``; otherwise
      fail closed so rock-preview cannot declare production cutover.
    """
    flag = parse_cutover_authorised(environ)
    if flag is None or flag is False:
        return False
    if deployment_mode != "production":
        raw = environ.get(ENV_CUTOVER_AUTHORISED)
        raise ProductionEnvError(
            f"{ENV_CUTOVER_AUTHORISED}={raw!r} is refused unless "
            f"{ENV_DEPLOYMENT_MODE}=production (got mode={deployment_mode!r}). "
            "rock-preview / prep cannot authorise production traffic cutover."
        )
    return True


def resolve_deployment_mode(environ: Mapping[str, str]) -> str:
    """Return ``development``, ``prep``, or ``production``."""
    raw = environ.get(ENV_DEPLOYMENT_MODE)
    value = "" if raw is None else raw.strip().lower()
    if value in DEVELOPMENT_MODES:
        return "development"
    if value in PREP_MODES:
        return "prep"
    if value in PRODUCTION_MODES:
        return "production"
    raise ProductionEnvError(
        f"{ENV_DEPLOYMENT_MODE}={raw!r} is not supported. "
        "Use unset/development, prep/cutover-prep/workers-prep, or production."
    )


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})
_EMBEDDED_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _embedded_minio_enabled(environ: Mapping[str, str]) -> bool:
    raw = (environ.get("DENT_S3_EMBEDDED") or "").strip().lower()
    return raw in _EMBEDDED_TRUTHY


def _endpoint_host_is_loopback(endpoint_url: str) -> bool:
    host = (urlparse(endpoint_url).hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def assert_production_object_storage_contract(
    environ: Mapping[str, str],
) -> str:
    """Fail closed: production must use S3; memory is never allowed.

    External production (``DENT_S3_EMBEDDED`` unset/false) must point at a
    reachable non-loopback S3/R2/compatible endpoint with full credentials.
    Loopback ``127.0.0.1`` / ``localhost`` is only accepted when embedded
    MinIO is explicitly enabled.
    """
    mode = resolve_deployment_mode(environ)
    if mode != "production":
        raise ProductionEnvError(
            "assert_production_object_storage_contract is only for "
            f"DENT_DEPLOYMENT_MODE=production (got {mode!r})"
        )
    raw = environ.get("DENT_OBJECT_STORAGE")
    if raw is None or raw.strip() == "":
        raise ObjectStorageConfigError(
            "production deployment requires DENT_OBJECT_STORAGE=s3. "
            "Unset defaults to in-memory in development only; production "
            "refuses the memory default so cutover cannot silently lose "
            "snapshot bytes. Set the S3 endpoint/bucket/keys before traffic flip."
        )
    backend = resolve_object_storage_backend(environ, default_memory=False)
    if backend != "s3":
        raise ObjectStorageConfigError(
            "production deployment refuses DENT_OBJECT_STORAGE="
            f"{raw.strip()!r}. Only s3 is accepted; "
            "DENT_OBJECT_STORAGE_ALLOW_MEMORY is ignored in production."
        )
    if (environ.get("DENT_OBJECT_STORAGE_ALLOW_MEMORY") or "").strip() == "1":
        raise ObjectStorageConfigError(
            "production deployment refuses DENT_OBJECT_STORAGE_ALLOW_MEMORY=1. "
            "Memory storage is process-local and not durable."
        )
    # Validate required S3 settings exist (fail closed before traffic assumes
    # a durable object store). Does not construct the boto3 client here.
    settings = S3ObjectStorageSettings.from_env(environ)
    embedded = _embedded_minio_enabled(environ)
    if not embedded and _endpoint_host_is_loopback(settings.endpoint_url):
        raise ObjectStorageConfigError(
            "production deployment with DENT_S3_EMBEDDED unset/false refuses "
            "a loopback DENT_S3_ENDPOINT_URL (127.0.0.1/localhost). "
            "Set a real external S3/R2 (or Railway bucket) endpoint, or "
            "set DENT_S3_EMBEDDED=1 only when the volume-backed MinIO binary "
            "is present in the image."
        )
    return backend


def build_deployment_object_storage(
    environ: Mapping[str, str] | None = None,
) -> ObjectStorage:
    """Build object storage honouring deployment-mode fail-closed contracts.

    - development: same as ``build_object_storage`` (memory default).
    - prep: same as ``build_worker_object_storage`` (explicit backend required).
    - production: S3 required; memory never allowed.
    """
    import os

    env = os.environ if environ is None else environ
    mode = resolve_deployment_mode(env)
    if mode == "development":
        return build_object_storage(env)
    if mode == "prep":
        return build_worker_object_storage(env)
    assert_production_object_storage_contract(env)
    return build_worker_object_storage(env)


def assert_production_dsn_durability(dsn: str) -> dict[str, str]:
    """Connect and fail closed unless Wave 3 durability settings hold.

    Matches ``persistence/durability.py``:
    ``synchronous_commit=on``, ``wal_level`` ∈ {replica, logical}, and either
    ``fsync=on`` or Neon ``fsync=off`` with ``synchronous_standby_names=walproposer``.
    Never weakens settings.
    """
    if not (dsn or "").strip():
        raise ProductionEnvError(
            "production/prep DSN is empty. Set DENT_STAGE21_DSN (or the "
            "service DSN) to a PostgreSQL URL with durable server settings."
        )
    try:
        with psycopg.connect(dsn) as conn:
            return configure_durable_connection(conn)
    except DurabilityError:
        raise
    except psycopg.Error as exc:
        raise ProductionEnvError(
            f"failed to verify DSN durability: {exc}"
        ) from exc


def assert_deployment_ready(
    environ: Mapping[str, str],
    *,
    dsn: str | None = None,
) -> dict[str, Any]:
    """Validate deployment-mode contracts for prep or production.

    Development mode returns a no-op report. Prep verifies storage selection
    and optional DSN durability; refuses a truthy cutover flag.
    Production requires S3 + DSN durability; a truthy
    ``DENT_CUTOVER_AUTHORISED`` is accepted only after those contracts pass
    (Wave 7 deliberate flip). Does not flip DNS/URL by itself.
    """
    mode = resolve_deployment_mode(environ)
    cutover_authorised = assert_cutover_authorisation(
        environ, deployment_mode=mode
    )
    report: dict[str, Any] = {
        "deployment_mode": mode,
        "object_storage": None,
        "durability": None,
        "cutover_authorised": cutover_authorised,
        "cutover_env": (environ.get(ENV_CUTOVER_AUTHORISED) or "").strip()
        or "unset",
    }
    if mode == "development":
        report["object_storage"] = resolve_object_storage_backend(
            environ, default_memory=True
        )
        return report

    if mode == "production":
        report["object_storage"] = assert_production_object_storage_contract(
            environ
        )
        if not dsn:
            raise ProductionEnvError(
                "production mode requires a DSN for durability lock-in"
            )
        report["durability"] = assert_production_dsn_durability(dsn)
        return report

    # prep — still refuse truthy via assert_cutover_authorisation above
    report["object_storage"] = resolve_object_storage_backend(
        environ, default_memory=False
    )
    if dsn:
        report["durability"] = assert_production_dsn_durability(dsn)
    return report


def production_env_contract_doc() -> str:
    """Human-readable env contract for docs / CLI help."""
    return (
        "Production cutover env contract (Wave 7 deliberate flip):\n"
        f"  {ENV_CUTOVER_AUTHORISED}=false  # pre-flip / lock-in\n"
        f"  {ENV_CUTOVER_AUTHORISED}=true   # only after S3 + DSN prechecks; "
        "truthy refused in prep/rock-preview\n"
        f"  {ENV_DEPLOYMENT_MODE}=production\n"
        "  DENT_OBJECT_STORAGE=s3\n"
        "  DENT_S3_EMBEDDED=0  # external S3/R2/Railway bucket; "
        "loopback endpoint refused unless embedded MinIO=1\n"
        "  DENT_S3_ENDPOINT_URL / DENT_S3_BUCKET / "
        "DENT_S3_ACCESS_KEY_ID / DENT_S3_SECRET_ACCESS_KEY\n"
        "  DENT_STAGE21_DSN=<postgres url with "
        f"synchronous_commit={REQUIRED_SYNCHRONOUS_COMMIT}, "
        f"fsync={REQUIRED_FSYNC} or Neon fsync=off+"
        "synchronous_standby_names=walproposer, "
        f"wal_level in {sorted(ALLOWED_WAL_LEVELS)}>\n"
        "  DENT_STAGING_ALLOW_RESET must stay unset/off\n"
        "Prep workers (rock-preview): "
        f"{ENV_DEPLOYMENT_MODE}=prep|cutover-prep|workers-prep; "
        f"{ENV_CUTOVER_AUTHORISED}=false; "
        "explicit DENT_OBJECT_STORAGE; never treat as traffic cutover.\n"
        "Live SQLite MVP `dent` must NOT set "
        f"{ENV_DEPLOYMENT_MODE}=production until the deliberate flip."
    )
