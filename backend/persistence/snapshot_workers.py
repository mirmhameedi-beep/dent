"""Separate-process entrypoints for snapshot verify/publish, recovery, and retention.

These commands are worker-shaped: they read the environment, open their own
object-storage client and PostgreSQL connection, do one pass (or a loop), and
exit. Prep Railway cron wiring lives under ``deploy/workers/``; that is not
production traffic and does not authorise cutover.

``verify-publish`` checks an object that is already stored and CAS-publishes
it. It does not capture, serialize, upload, or advance ``snapshot_jobs``.

``recover-publication`` resumes the publication outbox: jobs left in
``uploading`` / ``verifying`` / ``publishing`` with a pin whose object is
already durable get ``verify_and_publish_snapshot`` and the job is marked
``completed``. This covers crash-between-complete-and-publish. It does not
capture or upload. It is not a Railway cutover.

``reconcile-schedule`` runs the Gate 2.2.1 durable reconciler (create/coalesce
pending jobs). It does not claim jobs, capture, or publish.

``claim-capture-upload`` advances pending jobs through
``pending → claimed → capturing → serializing → uploading`` and optionally
through verify/publish to ``completed``. ``--dry-run`` lists claimable work
without mutating storage. Prefer this designed loop over a parallel system.

``prep-pass`` runs reconcile → claim-capture-upload → recover-publication once
(exit). Default: rock-preview prep. With ``--allow-production`` and
``DENT_DEPLOYMENT_MODE=production`` it is the production cron path (live
claim→capture→upload against prod DSN/S3). It does not flip public URL/DNS.

``lockin-check`` validates deployment-mode contracts (S3 required in
production, DSN durability knobs, ``cutover_authorised=false`` on this CLI)
and exits. It does not mutate stores, flip traffic, or set cutover authorised.

``recover`` calls ``recover_stone_state`` for one stone or every stone. It
does not capture, upload, or move ``last_snapshot_*``. The ``StoneCache`` it
fills is process-local and does not outlive the process.

``retain-cleanup`` reconciles open cleanup intents, then deletes objects the
retention plan has already declared unretained. It refuses to start on
implicit in-memory storage, because a fresh empty store would look like every
object was already absent and PostgreSQL cleanup would still complete.

``sweep-orphans`` lists snapshot keys with no registry row and leftover
startup probes. ``--dry-run`` does not delete. ``--apply`` exact-match
deletes a snapshot key only when it is strictly older than the apply grace
and a post-pause registry re-read still leaves it unprotected. Young
unregistered objects are listed and not deleted. It is opt-in, it is not
scheduled, and it does not authorise production cutover.

Run from ``backend``::

    python -m persistence.snapshot_workers verify-publish --help
    python -m persistence.snapshot_workers recover-publication --help
    python -m persistence.snapshot_workers reconcile-schedule --help
    python -m persistence.snapshot_workers claim-capture-upload --help
    python -m persistence.snapshot_workers prep-pass --help
    python -m persistence.snapshot_workers prep-pass --allow-production --help
    python -m persistence.snapshot_workers lockin-check --help
    python -m persistence.snapshot_workers recover --help
    python -m persistence.snapshot_workers retain-cleanup --help
    python -m persistence.snapshot_workers sweep-orphans --help
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from physics.asset import AssetIntegrityError

from .object_lifecycle import ObjectLifecycleDeleter
from .object_storage import ObjectStorage, ObjectStorageError, snapshot_object_key
from .object_storage_config import (
    ObjectStorageConfigError,
    build_worker_object_storage,
)
from .reconstruction import load_canonical_asset
from .snapshot_publish import (
    SnapshotVerificationError,
    verify_and_publish_snapshot,
)
from .snapshot_claim_capture import (
    ClaimCaptureItem,
    ClaimCaptureReport,
    run_claim_capture_upload_pass,
)
from .snapshot_publication_recovery import (
    PublicationRecoveryItem,
    PublicationRecoveryReport,
    run_publication_recovery_pass,
)
from .snapshot_recovery import RecoveryResult, recover_stone_state
from .production_env import (
    ProductionEnvError,
    assert_cutover_not_authorised,
    assert_deployment_ready,
    production_env_contract_doc,
    resolve_deployment_mode,
)
from .snapshot_retention import (
    ORPHAN_APPLY_GRACE,
    ORPHAN_APPLY_RECHECK_DELAY,
    CleanupProtectedError,
    CleanupResult,
    OrphanSweepResult,
    RetentionError,
    cleanup_snapshot,
    orphan_apply_grace_label,
    plan_snapshot_retention,
    reconcile_cleanup_intent,
    sweep_unregistered_objects,
)
from .snapshot_schedule import ReconcileResult, reconcile_stone_transactional
from .stone_service import StoneCache

EXIT_OK = 0
EXIT_OPERATIONAL = 1
EXIT_CONFIG = 2

_MEMORY_WARNING = (
    "WARNING: snapshot worker is using process-local in-memory object storage. "
    "Objects are not durable and are not shared with other processes. "
    "Cleanup treats missing keys as already absent and will still update "
    "PostgreSQL. This is not a production configuration."
)


class WorkerConfigError(Exception):
    """Invocation or environment is not runnable. Exit 2. Does not touch storage."""


@dataclass
class RetentionPassReport:
    reconciled: list[dict[str, object]] = field(default_factory=list)
    cleaned: list[dict[str, object]] = field(default_factory=list)
    skipped_protected: list[dict[str, object]] = field(default_factory=list)
    blocked: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blocked and not self.errors


def _result_dict(result: CleanupResult) -> dict[str, object]:
    return {
        "snapshot_id": str(result.snapshot_id),
        "stone_id": str(result.stone_id),
        "seq": result.seq,
        "status": result.status.value,
        "object_key": result.object_key,
        "detail": result.detail,
        "object_deleted": result.object_deleted,
        "registry_completed": result.registry_completed,
    }


def _require_dsn(explicit: str | None, environ: Mapping[str, str]) -> str:
    dsn = (explicit or environ.get("DENT_STAGE21_DSN") or "").strip()
    if not dsn:
        raise WorkerConfigError(
            "PostgreSQL DSN is required (--dsn or DENT_STAGE21_DSN). "
            "The value is not printed."
        )
    return dsn


def _parse_uuid(raw: str, *, flag: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise WorkerConfigError(f"{flag} is not a UUID.") from exc


def list_open_cleanup_snapshot_ids(dsn: str) -> list[uuid.UUID]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT snapshot_id
                FROM snapshot_cleanup_intents
                WHERE status IN ('authorized', 'object_deleted')
                ORDER BY authorized_at, snapshot_id
                """
            )
            return [row["snapshot_id"] for row in cur.fetchall()]


def list_stone_ids(dsn: str) -> list[uuid.UUID]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stone_id FROM stones ORDER BY stone_id")
            return [row["stone_id"] for row in cur.fetchall()]


def run_retention_pass(
    *,
    dsn: str,
    lifecycle: ObjectLifecycleDeleter,
    stone_id: uuid.UUID | None,
) -> RetentionPassReport:
    """Reconcile interrupted intents, then clean current candidates.

    Stops before any further delete when an intent or candidate fails.
    A blocked plan is recorded and that stone is not deleted; other stones
    are still planned. The report is not ``ok`` while anything is blocked.
    """
    if not isinstance(lifecycle, ObjectLifecycleDeleter):
        raise WorkerConfigError(
            "object storage adapter does not implement exact-match lifecycle delete"
        )
    report = RetentionPassReport()
    for snapshot_id in list_open_cleanup_snapshot_ids(dsn):
        try:
            result = reconcile_cleanup_intent(
                dsn=dsn, lifecycle=lifecycle, snapshot_id=snapshot_id
            )
        except CleanupProtectedError as exc:
            report.skipped_protected.append(
                {"snapshot_id": str(snapshot_id), "detail": str(exc)}
            )
            continue
        except RetentionError as exc:
            report.errors.append(
                f"reconcile snapshot_id={snapshot_id} failed: {exc}"
            )
            return report
        report.reconciled.append(_result_dict(result))

    stone_ids = [stone_id] if stone_id is not None else list_stone_ids(dsn)
    for sid in stone_ids:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            plan = plan_snapshot_retention(conn, stone_id=sid)
        if plan.cleanup_blocked:
            report.blocked.append(
                {
                    "stone_id": str(sid),
                    "reason": plan.block_reason or "retention plan blocked cleanup",
                }
            )
            continue
        for candidate in plan.cleanup_candidates:
            try:
                result = cleanup_snapshot(
                    dsn=dsn,
                    lifecycle=lifecycle,
                    stone_id=sid,
                    snapshot_id=candidate.snapshot_id,
                )
            except CleanupProtectedError as exc:
                report.skipped_protected.append(
                    {
                        "snapshot_id": str(candidate.snapshot_id),
                        "detail": str(exc),
                    }
                )
                continue
            except RetentionError as exc:
                report.errors.append(
                    f"cleanup snapshot_id={candidate.snapshot_id} failed: {exc}"
                )
                return report
            report.cleaned.append(_result_dict(result))
    return report


def _emit(payload: dict[str, object]) -> None:
    json.dump(payload, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    sys.stdout.flush()


def _sweep_payload(result: OrphanSweepResult) -> dict[str, object]:
    return {
        "command": "sweep-orphans",
        "dry_run": result.dry_run,
        "ok": result.ok,
        "orphan_keys": list(result.orphan_keys),
        "deleted_orphan_keys": list(result.deleted_orphan_keys),
        "probe_keys": list(result.probe_keys),
        "deleted_probe_keys": list(result.deleted_probe_keys),
        "skipped": [{"key": item.key, "reason": item.reason} for item in result.skipped],
        "errors": list(result.errors),
    }


def _retention_payload(report: RetentionPassReport) -> dict[str, object]:
    return {
        "command": "retain-cleanup",
        "ok": report.ok,
        "reconciled": report.reconciled,
        "cleaned": report.cleaned,
        "skipped_protected": report.skipped_protected,
        "blocked": report.blocked,
        "errors": report.errors,
    }


def _publication_item_dict(item: PublicationRecoveryItem) -> dict[str, object]:
    return {
        "job_id": str(item.job_id),
        "stone_id": None if item.stone_id is None else str(item.stone_id),
        "pin_seq": item.pin_seq,
        "outcome": item.outcome.value,
        "object_key": item.object_key,
        "publish_status": item.publish_status,
        "last_snapshot_seq": item.last_snapshot_seq,
        "detail": item.detail,
        "job_completed": item.job_completed,
    }


def _publication_payload(report: PublicationRecoveryReport) -> dict[str, object]:
    return {
        "command": "recover-publication",
        "ok": report.ok,
        "recovered": [_publication_item_dict(i) for i in report.recovered],
        "waiting": [_publication_item_dict(i) for i in report.waiting],
        "skipped": [_publication_item_dict(i) for i in report.skipped],
        "errors": [_publication_item_dict(i) for i in report.errors],
    }


def _reconcile_payload(results: list[ReconcileResult]) -> dict[str, object]:
    return {
        "command": "reconcile-schedule",
        "ok": True,
        "count": len(results),
        "results": [
            {
                "stone_id": str(r.stone_id),
                "action": r.action,
                "job_id": None if r.job_id is None else str(r.job_id),
                "requested_seq": r.requested_seq,
                "threshold_reasons": list(r.threshold_reasons),
                "eligible": r.evaluation.eligible,
            }
            for r in results
        ],
    }


def run_recover_publication(
    args: argparse.Namespace, *, dsn: str, storage: object
) -> int:
    """Resume CAS publication for outbox jobs stuck after object upload.

    Does not capture or upload. Completing a job after publish does not
    authorise Railway cutover.
    """
    stone_id = None
    if args.stone_id is not None:
        stone_id = _parse_uuid(args.stone_id, flag="--stone-id")
    elif not args.all_stones:
        raise WorkerConfigError("recover-publication requires --stone-id or --all.")
    asset_path = Path(args.asset)
    if not asset_path.is_file():
        raise WorkerConfigError(f"--asset is not a file: {asset_path}")
    try:
        asset = load_canonical_asset(asset_path)
    except AssetIntegrityError as exc:
        raise WorkerConfigError(f"--asset failed integrity checks: {exc}") from exc

    def once() -> int:
        try:
            report = run_publication_recovery_pass(
                dsn=dsn,
                storage=storage,  # type: ignore[arg-type]
                asset=asset,
                stone_id=stone_id,
                use_fast_core=False,
            )
        except psycopg.OperationalError:
            print(
                "database connection failed "
                f"({psycopg.OperationalError.__name__})",
                file=sys.stderr,
            )
            return EXIT_OPERATIONAL
        _emit(_publication_payload(report))
        if not report.ok:
            return EXIT_OPERATIONAL
        return EXIT_OK

    if args.interval is None:
        return once()
    while True:
        code = once()
        if code != EXIT_OK:
            return code
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("recover-publication interrupted", file=sys.stderr)
            return EXIT_OK


def run_reconcile_schedule(args: argparse.Namespace, *, dsn: str) -> int:
    """Create/coalesce pending snapshot jobs from durable thresholds.

    Does not claim jobs, capture, upload, or publish. Not a cutover.
    """
    stone_id = None
    if args.stone_id is not None:
        stone_id = _parse_uuid(args.stone_id, flag="--stone-id")
    elif not args.all_stones:
        raise WorkerConfigError("reconcile-schedule requires --stone-id or --all.")

    try:
        stone_ids = [stone_id] if stone_id is not None else list_stone_ids(dsn)
    except psycopg.OperationalError:
        print(
            "database connection failed "
            f"({psycopg.OperationalError.__name__})",
            file=sys.stderr,
        )
        return EXIT_OPERATIONAL

    results: list[ReconcileResult] = []
    for sid in stone_ids:
        assert sid is not None
        try:
            results.append(reconcile_stone_transactional(dsn, sid))
        except LookupError as exc:
            print(f"reconcile-schedule failed: {exc}", file=sys.stderr)
            return EXIT_OPERATIONAL
        except psycopg.OperationalError:
            print(
                "database connection failed "
                f"({psycopg.OperationalError.__name__})",
                file=sys.stderr,
            )
            return EXIT_OPERATIONAL
    _emit(_reconcile_payload(results))
    return EXIT_OK


def _claim_item_dict(item: ClaimCaptureItem) -> dict[str, object]:
    return {
        "job_id": str(item.job_id),
        "stone_id": None if item.stone_id is None else str(item.stone_id),
        "outcome": item.outcome.value,
        "pin_seq": item.pin_seq,
        "object_key": item.object_key,
        "final_status": item.final_status,
        "publish_status": item.publish_status,
        "detail": item.detail,
    }


def _claim_payload(report: ClaimCaptureReport) -> dict[str, object]:
    return {
        "command": "claim-capture-upload",
        "dry_run": report.dry_run,
        "ok": report.ok,
        "cutover_authorised": False,
        "items": [_claim_item_dict(i) for i in report.items],
    }


def run_claim_capture_upload(
    args: argparse.Namespace, *, dsn: str, storage: object
) -> int:
    """Advance pending jobs through claim → capture → serialize → upload.

    ``--dry-run`` lists claimable work without mutating DB or object storage.
    Does not authorise Railway cutover.
    """
    stone_id = None
    if args.stone_id is not None:
        stone_id = _parse_uuid(args.stone_id, flag="--stone-id")
    elif not args.all_stones:
        raise WorkerConfigError(
            "claim-capture-upload requires --stone-id or --all."
        )
    asset_path = Path(args.asset)
    if not asset_path.is_file():
        raise WorkerConfigError(f"--asset is not a file: {asset_path}")
    try:
        asset = load_canonical_asset(asset_path)
    except AssetIntegrityError as exc:
        raise WorkerConfigError(f"--asset failed integrity checks: {exc}") from exc

    lease_owner = (args.lease_owner or "").strip() or f"worker-{uuid.uuid4()}"
    publish = not bool(args.no_publish)

    def once() -> int:
        try:
            report = run_claim_capture_upload_pass(
                dsn=dsn,
                storage=storage,  # type: ignore[arg-type]
                asset=asset,
                stone_id=stone_id,
                lease_owner=lease_owner,
                dry_run=bool(args.dry_run),
                publish=publish,
                use_fast_core=False,
                limit=args.limit,
            )
        except psycopg.OperationalError:
            print(
                "database connection failed "
                f"({psycopg.OperationalError.__name__})",
                file=sys.stderr,
            )
            return EXIT_OPERATIONAL
        _emit(_claim_payload(report))
        if not report.ok:
            return EXIT_OPERATIONAL
        return EXIT_OK

    if args.interval is None:
        return once()
    while True:
        code = once()
        if code != EXIT_OK:
            return code
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("claim-capture-upload interrupted", file=sys.stderr)
            return EXIT_OK


def run_lockin_check(args: argparse.Namespace, *, dsn: str | None) -> int:
    """Validate deployment contracts without mutating state or flipping DNS/URL.

    Production mode requires S3 + durable DSN settings. Prep verifies storage
    selection and optional DSN durability. Prep / rock-preview still refuse a
    truthy ``DENT_CUTOVER_AUTHORISED``. Wave 7 production may report
    ``cutover_authorised: true`` when the deliberate flip flag is set and
    contracts pass — this command does not itself change public routing.
    """
    if bool(getattr(args, "print_contract_only", False)):
        print(production_env_contract_doc())
        return EXIT_OK
    env = os.environ
    try:
        ready = assert_deployment_ready(env, dsn=dsn)
    except (ProductionEnvError, ObjectStorageConfigError) as exc:
        raise WorkerConfigError(str(exc)) from exc
    command = "cutover-check" if bool(getattr(args, "cutover_check", False)) else "lockin-check"
    _emit(
        {
            "command": command,
            "ok": True,
            "dry_run": True,
            "deployment": ready,
            "cutover_authorised": bool(ready.get("cutover_authorised")),
            "contract": production_env_contract_doc(),
        }
    )
    return EXIT_OK


def run_prep_pass(args: argparse.Namespace, *, dsn: str, storage: object) -> int:
    """One-shot cron: reconcile → claim-capture-upload → recover-publication.

    Default: rock-preview / workers-prep. With ``--allow-production`` and
    ``DENT_DEPLOYMENT_MODE=production`` this is the live production worker
    path. Never flips public URL/DNS (``url_flip`` always false here).
    """
    env = os.environ
    assert_cutover_not_authorised(env)
    mode = resolve_deployment_mode(env)
    allow_production = bool(getattr(args, "allow_production", False))
    if mode == "production" and not allow_production:
        raise WorkerConfigError(
            "prep-pass refuses DENT_DEPLOYMENT_MODE=production unless "
            "--allow-production is set. Traffic cutover / public URL flip is a "
            "separate deliberate step; do not run prep-pass as a silent flip."
        )
    try:
        ready = assert_deployment_ready(env, dsn=dsn)
    except (ProductionEnvError, ObjectStorageConfigError) as exc:
        raise WorkerConfigError(str(exc)) from exc

    asset_path = Path(args.asset)
    if not asset_path.is_file():
        raise WorkerConfigError(f"--asset is not a file: {asset_path}")
    try:
        asset = load_canonical_asset(asset_path)
    except AssetIntegrityError as exc:
        raise WorkerConfigError(f"--asset failed integrity checks: {exc}") from exc

    dry = bool(args.dry_run)
    if mode == "production" and allow_production and dry:
        # Staged listing against prod contracts is allowed, but must not be
        # mistaken for the live pipeline.
        print(
            "WARNING: production prep-pass running with --dry-run "
            "(not live claim→capture→upload)",
            file=sys.stderr,
        )
    if not dry:
        # 1) reconcile (creates/coalesces pending jobs)
        reconcile_ns = argparse.Namespace(
            stone_id=None, all_stones=True, dsn=args.dsn
        )
        code = run_reconcile_schedule(reconcile_ns, dsn=dsn)
        if code != EXIT_OK:
            return code

    # 2) claim → capture → upload [(→ publish)] (or dry-run listing)
    claim_ns = argparse.Namespace(
        stone_id=None,
        all_stones=True,
        asset=args.asset,
        dry_run=dry,
        no_publish=bool(args.no_publish),
        lease_owner=args.lease_owner,
        limit=args.limit,
        interval=None,
        dsn=args.dsn,
    )
    code = run_claim_capture_upload(claim_ns, dsn=dsn, storage=storage)
    if code != EXIT_OK:
        return code

    # 3) publication recovery (skipped on dry-run — no mutations)
    if not dry:
        recover_ns = argparse.Namespace(
            stone_id=None,
            all_stones=True,
            asset=args.asset,
            interval=None,
            dsn=args.dsn,
        )
        code = run_recover_publication(recover_ns, dsn=dsn, storage=storage)
        if code != EXIT_OK:
            return code

    worker_role = "production" if (mode == "production" and allow_production) else "prep"
    _emit(
        {
            "command": "prod-pass" if worker_role == "production" else "prep-pass",
            "ok": True,
            "dry_run": dry,
            "live": not dry,
            "worker_role": worker_role,
            "url_flip": False,
            "deployment": ready,
            "cutover_authorised": False,
        }
    )
    return EXIT_OK


def run_verify_publish(args: argparse.Namespace, *, dsn: str, storage: object) -> int:
    stone_id = _parse_uuid(args.stone_id, flag="--stone-id")
    seq = int(args.seq)
    if seq < 0:
        raise WorkerConfigError("--seq must be >= 0.")
    state_version = seq if args.state_version is None else int(args.state_version)
    if state_version != seq:
        raise WorkerConfigError("--seq and --state-version must be equal.")
    asset_path = Path(args.asset)
    if not asset_path.is_file():
        raise WorkerConfigError(f"--asset is not a file: {asset_path}")
    object_key = args.object_key or snapshot_object_key(
        stone_id, seq=seq, state_version=state_version
    )
    asset = load_canonical_asset(asset_path)
    try:
        result = verify_and_publish_snapshot(
            dsn=dsn,
            storage=storage,  # type: ignore[arg-type]
            object_key=object_key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=seq,
            expected_state_version=state_version,
        )
    except SnapshotVerificationError as exc:
        print(f"verify-publish failed: {exc}", file=sys.stderr)
        return EXIT_OPERATIONAL
    except psycopg.OperationalError:
        print(
            f"database connection failed ({psycopg.OperationalError.__name__})",
            file=sys.stderr,
        )
        return EXIT_OPERATIONAL
    _emit(
        {
            "command": "verify-publish",
            "status": result.status.value,
            "snapshot_id": str(result.snapshot_id),
            "stone_id": str(result.stone_id),
            "seq": result.seq,
            "state_version": result.state_version,
            "object_key": result.object_key,
            "last_snapshot_seq": result.last_snapshot_seq,
            "last_verified_at_seq": result.last_verified_at_seq,
            "superseded_by_seq": result.superseded_by_seq,
        }
    )
    return EXIT_OK


def run_retain_cleanup(args: argparse.Namespace, *, dsn: str, storage: object) -> int:
    if not isinstance(storage, ObjectLifecycleDeleter):
        raise WorkerConfigError(
            "object storage adapter does not implement exact-match lifecycle delete"
        )
    stone_id = None
    if args.stone_id:
        stone_id = _parse_uuid(args.stone_id, flag="--stone-id")

    def once() -> int:
        try:
            report = run_retention_pass(
                dsn=dsn, lifecycle=storage, stone_id=stone_id
            )
        except psycopg.OperationalError:
            print(
                "database connection failed "
                f"({psycopg.OperationalError.__name__})",
                file=sys.stderr,
            )
            return EXIT_OPERATIONAL
        except RetentionError as exc:
            print(f"retain-cleanup failed: {exc}", file=sys.stderr)
            return EXIT_OPERATIONAL
        _emit(_retention_payload(report))
        if not report.ok:
            return EXIT_OPERATIONAL
        return EXIT_OK

    if args.interval is None:
        return once()
    while True:
        code = once()
        if code != EXIT_OK:
            return code
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("retain-cleanup interrupted", file=sys.stderr)
            return EXIT_OK


def run_sweep_orphans(args: argparse.Namespace, *, dsn: str, storage: object) -> int:
    """List or exact-delete unregistered keys and startup-probe leftovers.

    Requires ``--dry-run`` or ``--apply``. ``--apply`` uses the default grace
    window and post-pause re-read; this command cannot shrink that window.
    Does not capture, publish, or move ``last_snapshot_*``. Does not change
    the default object store.
    """
    if not isinstance(storage, ObjectStorage) or not isinstance(
        storage, ObjectLifecycleDeleter
    ):
        raise WorkerConfigError(
            "object storage adapter does not implement listing and "
            "exact-match lifecycle delete"
        )
    try:
        result = sweep_unregistered_objects(
            storage=storage,
            lifecycle=storage,
            dry_run=not bool(args.apply),
            dsn=dsn,
        )
    except psycopg.OperationalError:
        print(
            "database connection failed "
            f"({psycopg.OperationalError.__name__})",
            file=sys.stderr,
        )
        return EXIT_OPERATIONAL
    except RetentionError as exc:
        print(f"sweep-orphans failed: {exc}", file=sys.stderr)
        return EXIT_OPERATIONAL
    _emit(_sweep_payload(result))
    if not result.ok:
        return EXIT_OPERATIONAL
    return EXIT_OK


def _recovery_result_dict(result: RecoveryResult) -> dict[str, object]:
    source = None if result.recovery_source is None else result.recovery_source.value
    return {
        "stone_id": str(result.stone_id),
        "outcome": result.outcome.value,
        "success": result.success,
        "original_tip_seq": result.original_tip_seq,
        "original_tip_state_version": result.original_tip_state_version,
        "recovered_seq": result.recovered_seq,
        "recovered_state_version": result.recovered_state_version,
        "recovery_source": source,
        "snapshot_seq": result.snapshot_seq,
        "snapshot_id": None if result.snapshot_id is None else str(result.snapshot_id),
        "events_replayed": result.events_replayed,
        "watermark_advanced": result.watermark_advanced,
        "cache_installed": result.cache_installed,
        "fallback_required": result.fallback_required,
        "detail": result.detail,
    }


def run_recover(args: argparse.Namespace, *, dsn: str, storage: object) -> int:
    """Recover one stone, or every stone, without publishing or cleaning.

    ``last_snapshot_*`` is left to ``recover_stone_state``, which does not move
    it. This command does not capture or upload. A failed stone is reported
    and the pass continues so one stone cannot hide another; the process
    exits non-zero if any stone did not install.
    """
    stone_id = None
    if args.stone_id is not None:
        stone_id = _parse_uuid(args.stone_id, flag="--stone-id")
    elif not args.all_stones:
        raise WorkerConfigError("recover requires --stone-id or --all.")
    asset_path = Path(args.asset)
    if not asset_path.is_file():
        raise WorkerConfigError(f"--asset is not a file: {asset_path}")
    try:
        asset = load_canonical_asset(asset_path)
    except AssetIntegrityError as exc:
        raise WorkerConfigError(f"--asset failed integrity checks: {exc}") from exc

    if stone_id is not None:
        stone_ids = [stone_id]
    else:
        try:
            stone_ids = list_stone_ids(dsn)
        except psycopg.OperationalError:
            print(
                "database connection failed "
                f"({psycopg.OperationalError.__name__})",
                file=sys.stderr,
            )
            return EXIT_OPERATIONAL

    cache = StoneCache()
    results: list[RecoveryResult] = []
    for sid in stone_ids:
        results.append(
            recover_stone_state(
                dsn=dsn,
                storage=storage,  # type: ignore[arg-type]
                asset=asset,
                stone_id=sid,
                cache=cache,
            )
        )
    ok = all(item.success for item in results)
    _emit(
        {
            "command": "recover",
            "ok": ok,
            "cache_scope": "process-local",
            "count": len(results),
            "results": [_recovery_result_dict(item) for item in results],
        }
    )
    if not ok:
        return EXIT_OPERATIONAL
    return EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m persistence.snapshot_workers",
        description=(
            "Snapshot worker CLI: verify/publish, recover-publication, "
            "reconcile-schedule, claim-capture-upload, prep-pass, recover, "
            "retain-cleanup, sweep-orphans. Prep Railway wiring is under "
            "deploy/workers/ (rock-preview). Does not authorise production "
            "cutover."
        ),
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="PostgreSQL DSN. Defaults to DENT_STAGE21_DSN. Never echoed.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    publish = sub.add_parser(
        "verify-publish",
        help="Verify an already-stored object and CAS-publish it.",
    )
    publish.add_argument("--stone-id", required=True)
    publish.add_argument("--seq", required=True, type=int)
    publish.add_argument("--state-version", type=int, default=None)
    publish.add_argument(
        "--object-key",
        default=None,
        help="Defaults to the canonical snapshot key for this stone and seq.",
    )
    publish.add_argument(
        "--asset",
        required=True,
        help="Path to the canonical stone asset used for verification.",
    )

    recover_pub = sub.add_parser(
        "recover-publication",
        help="CAS-publish stored objects for stuck outbox jobs.",
        description=(
            "Resume uploading/verifying/publishing snapshot_jobs whose pin "
            "object is already durable. Completes the job after publish. "
            "Does not capture or upload. Does not deploy Railway or "
            "authorise production cutover."
        ),
    )
    recover_pub_target = recover_pub.add_mutually_exclusive_group(required=True)
    recover_pub_target.add_argument("--stone-id", default=None)
    recover_pub_target.add_argument(
        "--all",
        action="store_true",
        dest="all_stones",
        help="Recover publication for every stuck outbox job.",
    )
    recover_pub.add_argument(
        "--asset",
        required=True,
        help="Path to the canonical stone asset used for verification.",
    )
    recover_pub.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Repeat until interrupted. Minimum 1 second. Omit for one pass.",
    )

    reconcile = sub.add_parser(
        "reconcile-schedule",
        help="Create/coalesce pending snapshot jobs from durable thresholds.",
        description=(
            "Run reconcile_stone_transactional for one stone or every stone. "
            "Does not claim, capture, upload, or publish. Does not deploy "
            "Railway or authorise production cutover."
        ),
    )
    reconcile_target = reconcile.add_mutually_exclusive_group(required=True)
    reconcile_target.add_argument("--stone-id", default=None)
    reconcile_target.add_argument(
        "--all",
        action="store_true",
        dest="all_stones",
        help="Reconcile every stone.",
    )

    claim = sub.add_parser(
        "claim-capture-upload",
        help="Claim pending jobs and run capture → serialize → upload.",
        description=(
            "Advance snapshot_jobs through pending→claimed→capturing→"
            "serializing→uploading and optionally verify/publish to completed. "
            "--dry-run lists claimable work without mutating DB or storage. "
            "Does not authorise production cutover."
        ),
    )
    claim_target = claim.add_mutually_exclusive_group(required=True)
    claim_target.add_argument("--stone-id", default=None)
    claim_target.add_argument(
        "--all",
        action="store_true",
        dest="all_stones",
        help="Process every claimable job.",
    )
    claim.add_argument(
        "--asset",
        required=True,
        help="Path to the canonical stone asset used for capture/verify.",
    )
    claim.add_argument(
        "--dry-run",
        action="store_true",
        help="List claimable jobs and planned pins. Does not mutate.",
    )
    claim.add_argument(
        "--no-publish",
        action="store_true",
        help="Stop after durable upload; leave job for recover-publication.",
    )
    claim.add_argument(
        "--lease-owner",
        default=None,
        help="Lease owner id (default: random worker-* UUID).",
    )
    claim.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max jobs to process in this pass.",
    )
    claim.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Repeat until interrupted. Minimum 1 second. Omit for one pass.",
    )

    prep = sub.add_parser(
        "prep-pass",
        help="One-shot: reconcile + claim-capture-upload + recover-publication.",
        description=(
            "Railway cron entrypoint. Runs reconcile-schedule, "
            "claim-capture-upload, and recover-publication once then exits. "
            "Default: rock-preview / DENT_DEPLOYMENT_MODE=prep. "
            "Production live path: DENT_DEPLOYMENT_MODE=production plus "
            "--allow-production (deploy/workers/run_prod_pass.sh). "
            "Does not flip public URL/DNS."
        ),
    )
    prep.add_argument(
        "--asset",
        required=True,
        help="Path to the canonical stone asset.",
    )
    prep.add_argument(
        "--dry-run",
        action="store_true",
        help="Reconcile is skipped for mutations in claim; claim is dry-run.",
    )
    prep.add_argument(
        "--no-publish",
        action="store_true",
        help="Claim path stops after upload.",
    )
    prep.add_argument(
        "--lease-owner",
        default=None,
        help="Lease owner id for claim-capture-upload.",
    )
    prep.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max jobs for claim-capture-upload.",
    )
    prep.add_argument(
        "--allow-production",
        action="store_true",
        help=(
            "Required to run when DENT_DEPLOYMENT_MODE=production. "
            "Still does not authorise traffic cutover by itself."
        ),
    )

    lockin = sub.add_parser(
        "lockin-check",
        help="Validate prod/prep contracts without flipping DNS/URL.",
        description=(
            "Fail-closed check for production/prep env contracts. Production "
            "requires DENT_OBJECT_STORAGE=s3 and a DSN with "
            "synchronous_commit=on, wal_level replica|logical, and either "
            "fsync=on or Neon fsync=off with walproposer. "
            "Prep refuses a truthy DENT_CUTOVER_AUTHORISED. Wave 7 production "
            "may emit cutover_authorised=true when the deliberate flip flag is "
            "set after those contracts pass. Does not mutate stores or flip "
            "DNS/URL."
        ),
    )
    lockin.add_argument(
        "--print-contract-only",
        action="store_true",
        help="Print the human-readable env contract and exit 0.",
    )

    cutover = sub.add_parser(
        "cutover-check",
        help="Wave 7 alias of lockin-check (reports cutover_authorised).",
        description=(
            "Same fail-closed contracts as lockin-check. Use after wiring "
            "production S3 + DSN and setting DENT_CUTOVER_AUTHORISED for the "
            "deliberate flip. Does not mutate stores or flip DNS/URL."
        ),
    )
    cutover.add_argument(
        "--print-contract-only",
        action="store_true",
        help="Print the human-readable env contract and exit 0.",
    )

    recover = sub.add_parser(
        "recover",
        help="Recover published stone state in this process.",
        description=(
            "Call recover_stone_state for one stone or every stone. "
            "Does not capture, upload, or move last_snapshot_*. "
            "The StoneCache is process-local and does not outlive this process. "
            "This does not deploy Railway or authorise production cutover."
        ),
    )
    recover_target = recover.add_mutually_exclusive_group(required=True)
    recover_target.add_argument("--stone-id", default=None)
    recover_target.add_argument(
        "--all",
        action="store_true",
        dest="all_stones",
        help="Recover every stone. Required when --stone-id is omitted.",
    )
    recover.add_argument(
        "--asset",
        required=True,
        help="Path to the canonical stone asset used for reconstruction.",
    )

    retain = sub.add_parser(
        "retain-cleanup",
        help="Reconcile cleanup intents and delete unretained snapshot objects.",
    )
    target = retain.add_mutually_exclusive_group(required=True)
    target.add_argument("--stone-id", default=None)
    target.add_argument(
        "--all",
        action="store_true",
        dest="all_stones",
        help="Required when --stone-id is omitted, so a bare invocation cannot sweep every stone.",
    )
    retain.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Repeat until interrupted. Minimum 1 second. Omit for one pass.",
    )

    grace_label = orphan_apply_grace_label(ORPHAN_APPLY_GRACE)
    sweep = sub.add_parser(
        "sweep-orphans",
        help="List or exact-delete unregistered keys and probe leftovers.",
        description=(
            "List snapshot keys with no stone_snapshots row, no open or "
            "cancelled cleanup intent, and no active snapshot job, plus "
            "leftover startup probe keys. --dry-run does not delete. "
            f"--apply deletes an orphan only when it is older than {grace_label}, "
            "a fresh check after a "
            f"{ORPHAN_APPLY_RECHECK_DELAY:g}s pause still leaves it unprotected, "
            "and stored metadata still matches. Objects newer than that grace, "
            "or with no stored timestamp, are skipped. Probe leftovers are one "
            "exact key at a time and are not covered by the grace window. "
            "This does not deploy Railway or authorise production cutover."
        ),
    )
    sweep_mode = sweep.add_mutually_exclusive_group(required=True)
    sweep_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="List orphans and probe leftovers. Does not delete.",
    )
    sweep_mode.add_argument(
        "--apply",
        action="store_true",
        help="Exact-match delete listed orphans and sweep probe leftovers.",
    )
    return parser


def main(
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    env = os.environ if environ is None else environ
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return EXIT_CONFIG if code is None else int(code)

    try:
        if args.command in {
            "retain-cleanup",
            "recover-publication",
            "claim-capture-upload",
        } and (args.interval is not None):
            if args.interval < 1:
                raise WorkerConfigError("--interval must be >= 1 second.")
        # Schedule reconcile is DB-only: require DSN, never open object storage.
        if args.command == "reconcile-schedule":
            dsn = _require_dsn(args.dsn, env)
            return run_reconcile_schedule(args, dsn=dsn)
        # Lock-in / cutover check: contracts only; optional DSN; no object-store open.
        if args.command in {"lockin-check", "cutover-check"}:
            args.cutover_check = args.command == "cutover-check"
            dsn = None
            if not bool(getattr(args, "print_contract_only", False)):
                raw_dsn = (args.dsn or env.get("DENT_STAGE21_DSN") or "").strip()
                mode = resolve_deployment_mode(env)
                if mode == "production" and not raw_dsn:
                    raise WorkerConfigError(
                        f"{args.command} in production mode requires "
                        "--dsn or DENT_STAGE21_DSN for durability verification."
                    )
                dsn = raw_dsn or None
            return run_lockin_check(args, dsn=dsn)
        # Storage-backed commands: refuse bad/implicit storage before touching DSN
        # so fail-closed messages stay about the object store configuration.
        storage = build_worker_object_storage(env)
        if (env.get("DENT_OBJECT_STORAGE") or "").strip().lower() in {
            "memory",
            "in-memory",
            "inmemory",
        }:
            print(_MEMORY_WARNING, file=sys.stderr)
        dsn = _require_dsn(args.dsn, env)
        if args.command == "verify-publish":
            return run_verify_publish(args, dsn=dsn, storage=storage)
        if args.command == "recover-publication":
            return run_recover_publication(args, dsn=dsn, storage=storage)
        if args.command == "claim-capture-upload":
            return run_claim_capture_upload(args, dsn=dsn, storage=storage)
        if args.command == "prep-pass":
            return run_prep_pass(args, dsn=dsn, storage=storage)
        if args.command == "recover":
            return run_recover(args, dsn=dsn, storage=storage)
        if args.command == "retain-cleanup":
            return run_retain_cleanup(args, dsn=dsn, storage=storage)
        if args.command == "sweep-orphans":
            return run_sweep_orphans(args, dsn=dsn, storage=storage)
        raise WorkerConfigError(f"unknown command {args.command!r}")
    except (WorkerConfigError, ObjectStorageConfigError, ProductionEnvError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG
    except ObjectStorageError as exc:
        print(f"object storage failed: {exc}", file=sys.stderr)
        return EXIT_OPERATIONAL
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return EXIT_OPERATIONAL


if __name__ == "__main__":
    sys.exit(main())
