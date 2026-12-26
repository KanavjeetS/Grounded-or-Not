"""Installed-wheel, three-phase rehearsal against a disposable local database."""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
from importlib import metadata
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from uuid import uuid4

BASE = "26d52965d5fe79c8fbf7e7a58c9a243b9a0b550b"
ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = {"answer": "The library opens on Monday.", "policy_set": "The library is closed on Monday."}
KEY = sha256(b"synthetic-rollout-rehearsal-key").hexdigest()


class DrillCheckFailed(RuntimeError):
    """The supplied reason is always a fixed, non-sensitive source-code label."""


def expect(condition, reason):
    if not condition:
        raise DrillCheckFailed(reason)


SAFE_DIAGNOSTICS = {
    'PostgreSQL mode requires dedicated hosted CI',
    'batch count changed',
    'batch did not finish successfully',
    'batch schema changed across rollback rehearsal',
    'batch schema inspection returned no rows',
    'cross-tenant receipt or report visible',
    'database operation failed',
    'disposable cleanup failed',
    'disposable rows remain',
    'filesystem failure',
    'idempotent retry created a duplicate',
    'import failure',
    'invalid data',
    'new receipt lost on rollback',
    'new report content lost on rollback',
    'old binary falsely replayed a new profile',
    'old report did not replay',
    'old request was not durable',
    'prior idempotency fingerprint changed',
    'prior queue lost',
    'prior receipt changed',
    'prior report changed',
    'profile allowed delivery',
    'profile report crossed tenant',
    'profile widened delivery',
    'recovered pre-upgrade job report differs',
    'refusing any non-CI service',
    'rollback not completed',
    'rollback queue not drained',
    'rollback widened delivery',
    'runtime failure',
    'unexpected baseline report',
    'unexpected exception',
    'unexpected worker reservation',
    'wrong imported release package',
}

def command(args, *, cwd=None, env=None, timeout=90):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=timeout)
    if result.returncode != 0:
        # Avoid leaking database URLs or environment data in CI error output.
        if "--phase" in args:
            phase_name = args[args.index("--phase") + 1]
            try:
                issue = json.loads(result.stdout)
            except (ValueError, UnicodeError):
                issue = {}
            # Child emits only a fixed assertion or exception-type and phase; never
            # forward stdout/stderr or a raw exception string from the database.
            label = issue.get("label") if isinstance(issue, dict) else None
            if not isinstance(label, str) or label not in SAFE_DIAGNOSTICS:
                label = "child failed before structured diagnostics"
            raise RuntimeError(f"Rehearsal phase {phase_name} failed: {label}")
        raise RuntimeError(f"Rehearsal command failed: {Path(args[0]).name}, exit={result.returncode}")
    return result.stdout


def package(revision, root):
    source = root / "source"
    source.mkdir(parents=True)
    archive = command(["git", "archive", "--format=tar", revision], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as content:
        content.extractall(source, filter="data")
    wheel_dir = root / "wheel"
    command(["uv", "build", "--wheel", "--out-dir", str(wheel_dir)], cwd=source)
    [wheel] = wheel_dir.glob("*.whl")
    target = root / "site"
    command(["uv", "pip", "install", "--python", sys.executable, "--no-deps", "--target", str(target), str(wheel)])
    return target, sha256(wheel.read_bytes()).hexdigest()


def configure(store, tmp):
    pg = {}
    if store == "postgres-ci":
        expect(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("CI") == "true",
               "PostgreSQL mode requires dedicated hosted CI")
        for key, role in (("GROUNDED_BATCH_DATABASE_URL", "grounded_app"),
                          ("GROUNDED_BATCH_WORKER_DATABASE_URL", "grounded_worker"),
                          ("GROUNDED_BATCH_MIGRATION_DATABASE_URL", "postgres")):
            uri = os.environ.get(key, "")
            p = urlsplit(uri)
            expect(p.scheme == "postgresql" and p.hostname == "localhost" and p.port == 5432
                   and p.username == role and p.path == "/grounded" and not p.query and not p.fragment,
                   "refusing any non-CI service")
            pg[key] = uri
        pg.update(GROUNDED_BATCH_RUNTIME_DATABASE_ROLE="grounded_app", GROUNDED_BATCH_WORKER_DATABASE_ROLE="grounded_worker")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GROUNDED_", "OTEL_", "PG", "PYTHON"))}
    env.update(pg, GROUNDED_BATCH_WORKER_MODE="external")
    if store == "sqlite":
        env["GROUNDED_BATCH_STORE_DIR"] = str(tmp / "database")
    return env


def phase(mode, state_path):
    from grounded import api, batch_jobs
    from grounded.contracts import GroundedVerificationRequest
    from grounded.replay import replay_report
    from grounded.verifier import verify
    from grounded import verifier

    state = json.loads(state_path.read_text())
    owner, other = state["owner"], state["other"]
    target = Path(os.environ["PYTHONPATH"]).resolve()
    expect(Path(verifier.__file__).resolve().is_relative_to(target), "wrong imported release package")
    if os.environ.get("GROUNDED_BATCH_MIGRATION_DATABASE_URL"):
        from grounded.batch_postgres import _initialize_schema
        _initialize_schema(os.environ["GROUNDED_BATCH_MIGRATION_DATABASE_URL"])

    def digest(raw):
        return sha256(json.dumps([raw], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    def work(batch):
        worker = f"{mode}-worker"
        expect(batch_jobs.claim_queued_batch(worker) == (batch, owner), "unexpected worker reservation")
        asyncio.run(api._run_verification_batch(batch, owner, worker_id=worker, already_claimed=True))
        receipt = batch_jobs.get_batch(batch, owner)
        expect((receipt["status"], receipt["succeeded"], receipt["failed"]) == ("succeeded", 1, 0),
               "batch did not finish successfully")
        return receipt, batch_jobs.batch_items(batch, owner)[0]["report"]

    def check_prior(batch, receipt, report):
        expect(batch_jobs.get_batch(batch, owner) == receipt, "prior receipt changed")
        item = batch_jobs.batch_items(batch, owner)[0]
        expect(item["report"] == report, "prior report changed")
        expect(batch_jobs.get_batch(batch, other) is None and batch_jobs.batch_items(batch, other) is None,
               "cross-tenant receipt or report visible")
        replay = replay_report(report, {"answer": PAYLOAD["answer"], "policy": PAYLOAD["policy_set"]})
        expect(replay["matched"], "old report did not replay")

    def verify_old_key(raw):
        batch = batch_jobs.create_batch(owner, [raw], idempotency_key_hash=KEY, request_hash=digest(raw))
        expect(batch == state["pending"], "idempotent retry created a duplicate")
        return batch

    if mode == "baseline":
        # One previously completed receipt from a validated minimal item (the old HTTP
        # producer wrote extra nulls; preserve that actual producer shape separately).
        completed = batch_jobs.create_batch(owner, [json.dumps(PAYLOAD)])
        receipt, report = work(completed)
        expect(report == verify(PAYLOAD["answer"], PAYLOAD["policy_set"]), "unexpected baseline report")
        raw = api._validated_request(GroundedVerificationRequest.model_validate(PAYLOAD)).model_dump_json()
        queued = batch_jobs.create_batch(owner, [raw], idempotency_key_hash=KEY, request_hash=digest(raw))
        state.update(completed=completed, prior_receipt=receipt, prior_report=report, pending=queued, old_request=raw)
        expect(batch_jobs.get_batch(queued, owner)["status"] == "queued", "old request was not durable")
    elif mode == "upgrade":
        check_prior(state["completed"], state["prior_receipt"], state["prior_report"])
        request = api._validated_request(GroundedVerificationRequest.model_validate(PAYLOAD))
        raw = api._batch_identity_payload(request)
        expect(raw == state["old_request"], "prior idempotency fingerprint changed")
        verify_old_key(raw)
        expect(batch_jobs.get_batch(state["pending"], owner)["status"] == "queued", "prior queue lost")
        receipt, report = work(state["pending"])
        expect(report == state["prior_report"], "recovered pre-upgrade job report differs")
        state.update(pending_receipt=receipt, pending_report=report)
        profiles = {}
        for field in ("entailment_screen", "entailment_model_screen"):
            raw = json.dumps({**PAYLOAD, field: True})
            batch = batch_jobs.create_batch(owner, [raw])
            receipt, report = work(batch)
            expect(report["provenance"]["degraded"] is True, "profile widened delivery")
            expect(api.decide_delivery(report)["action"] == "handoff", "profile allowed delivery")
            profiles[field] = {"batch": batch, "receipt": receipt, "report": report}
        state["profiles"] = profiles
        # Drain checkpoint: no candidate-only queue rows may be left for the old worker.
        drained = batch_jobs.list_batches(owner, limit=100)
        expect(all(row["status"] == "succeeded" for row in drained), "rollback queue not drained")
    else:
        check_prior(state["completed"], state["prior_receipt"], state["prior_report"])
        check_prior(state["pending"], state["pending_receipt"], state["pending_report"])
        raw = api._validated_request(GroundedVerificationRequest.model_validate(PAYLOAD)).model_dump_json()
        verify_old_key(raw)
        for data in state["profiles"].values():
            batch = data["batch"]
            expect(batch_jobs.batch_items(batch, other) is None, "profile report crossed tenant")
            expect(batch_jobs.get_batch(batch, owner) == data["receipt"], "new receipt lost on rollback")
            [item] = batch_jobs.batch_items(batch, owner)
            expect(item["report"] == data["report"], "new report content lost on rollback")
            replay = replay_report(item["report"], {"answer": PAYLOAD["answer"], "policy": PAYLOAD["policy_set"]})
            expect(not replay["matched"], "old binary falsely replayed a new profile")
            expect(api.decide_delivery(item["report"])["action"] == "handoff", "rollback widened delivery")
        all_batches = [state["completed"], state["pending"], *(x["batch"] for x in state["profiles"].values())]
        expect(len(batch_jobs.list_batches(owner, limit=100)) == len(all_batches), "batch count changed")
        for batch in all_batches:
            expect(batch_jobs.delete_batch(batch, owner) is True, "disposable cleanup failed")
        expect(not batch_jobs.list_batches(owner), "disposable rows remain")
        state["rollback_verified"] = True
    # Compare actual persisted table and index/column structure after each install.
    connection = batch_jobs._connect(owner)
    try:
        if os.environ.get("GROUNDED_BATCH_DATABASE_URL"):
            schema = connection.execute(
                "SELECT table_name, column_name, ordinal_position, data_type, is_nullable "
                "FROM information_schema.columns WHERE table_schema = 'public' "
                "AND table_name IN ('verification_batches', 'verification_batch_items', "
                "'verification_batch_webhook_events') ORDER BY table_name, ordinal_position"
            ).fetchall()
        else:
            schema = connection.execute(
                "SELECT type, name, sql FROM sqlite_master WHERE name LIKE 'verification_%' ORDER BY type, name"
            ).fetchall()
    finally:
        connection.close()
    expect(bool(schema), "batch schema inspection returned no rows")
    schema_hash = sha256(json.dumps([dict(r) for r in schema], sort_keys=True).encode()).hexdigest()
    if mode == "baseline":
        state["schema_sha256"] = schema_hash
    else:
        expect(schema_hash == state["schema_sha256"], "batch schema changed across rollback rehearsal")
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps({"phase": mode, "python": sys.version.split()[0],
                      "package": metadata.version("grounded-or-not"), "pipeline": verifier.PIPELINE_VERSION}))


def drill(store):
    start = time.monotonic()
    head = command(["git", "rev-parse", "HEAD"], cwd=ROOT).decode().strip()
    with tempfile.TemporaryDirectory(prefix="grounded-rollback-") as path:
        tmp = Path(path)
        env = configure(store, tmp)
        state_path = tmp / "state.json"
        state_path.write_text(json.dumps({"owner": f"rollback-{uuid4().hex}", "other": f"other-{uuid4().hex}"}))
        targets = {}
        identities = {}
        for name, rev in (("baseline", BASE), ("candidate", head)):
            targets[name], wheel_hash = package(rev, tmp / name)
            tree = command(["git", "rev-parse", f"{rev}^{{tree}}"], cwd=ROOT).decode().strip()
            identities[name] = {"revision": rev, "tree": tree, "wheel_sha256": wheel_hash}
        phases = []
        for mode, release in (("baseline", "baseline"), ("upgrade", "candidate"), ("rollback", "baseline")):
            env["PYTHONPATH"] = str(targets[release])
            raw = command([sys.executable, str(Path(__file__).resolve()), "--phase", mode, "--state", str(state_path)],
                          env=env, cwd=tmp, timeout=60)
            phases.append(json.loads(raw))
        completed = json.loads(state_path.read_text())
        expect(completed["rollback_verified"], "rollback not completed")
        return {"store": store, "releases": identities, "phases": phases,
                "old_report_hash": completed["prior_report"]["provenance"]["report_hash"],
                "prior_queue_preserved": True, "cross_version_idempotency": True,
                "receipts_and_old_replay_preserved": True, "tenant_isolation_verified": True,
                "new_reports_retained_old_replay_unmatched": True, "queue_drained_before_rollback": True,
                "cleanup_verified": True, "batch_schema_sha256": completed["schema_sha256"],
                "batch_schema_shape_preserved": True, "elapsed_seconds": round(time.monotonic() - start, 2),
                "production_rollback_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", choices=["sqlite", "postgres-ci"], default="sqlite")
    parser.add_argument("--phase", choices=["baseline", "upgrade", "rollback"])
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    if args.phase:
        import sqlite3
        try:
            phase(args.phase, args.state)
        except DrillCheckFailed as error:
            label = str(error) if str(error) in SAFE_DIAGNOSTICS else "unexpected exception"
            print(json.dumps({"label": label}))
            sys.exit(1)
        except Exception as error:
            label = ("import failure" if isinstance(error, ImportError) else
                     "database operation failed" if isinstance(error, sqlite3.Error) else
                     "filesystem failure" if isinstance(error, OSError) else
                     "invalid data" if isinstance(error, (ValueError, TypeError)) else
                     "runtime failure" if isinstance(error, RuntimeError) else "unexpected exception")
            print(json.dumps({"label": label}))
            sys.exit(1)
    else:
        print(json.dumps(drill(args.store), indent=2))
