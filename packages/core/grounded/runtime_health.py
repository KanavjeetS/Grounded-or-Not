"""Read-only diagnostics for the local Grounded service."""

import importlib.util
import json
import os
from concurrent.futures import Future, ThreadPoolExecutor, wait
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from grounded.verifier import PIPELINE_VERSION

_DEPENDENCY_PROBE_TIMEOUT_SECONDS = 1.5
_DEPENDENCY_PROBE_POOL = ThreadPoolExecutor(
    max_workers=8, thread_name_prefix="grounded-health"
)
_POSTGRES_DEPENDENCIES = {
    "policy_store_database": "GROUNDED_POLICY_STORE_DATABASE_URL",
    "impact_review_database": "GROUNDED_IMPACT_REVIEW_DATABASE_URL",
    "batch_database": "GROUNDED_BATCH_DATABASE_URL",
}
_REDIS_DEPENDENCIES = {
    "api_quota_redis": "GROUNDED_API_QUOTA_REDIS_URL",
    "idempotency_redis": "GROUNDED_API_IDEMPOTENCY_REDIS_URL",
}


def _probe_postgres(dsn: str) -> None:
    import psycopg

    with psycopg.connect(
        dsn,
        connect_timeout=1,
        options="-c statement_timeout=1000",
        autocommit=True,
    ) as connection:
        connection.execute("SELECT 1")


def _probe_redis(url: str) -> None:
    from redis import Redis

    client = Redis.from_url(
        url, socket_connect_timeout=1, socket_timeout=1, retry_on_timeout=False
    )
    try:
        client.ping()
    finally:
        client.close()


def _dependency_checks() -> dict[str, dict[str, str]]:
    checks: dict[str, dict[str, str]] = {}
    pending: dict[str, Future[None]] = {}
    for name, variable in _POSTGRES_DEPENDENCIES.items():
        dsn = os.environ.get(variable, "").strip()
        if dsn:
            pending[name] = _DEPENDENCY_PROBE_POOL.submit(_probe_postgres, dsn)
    for name, variable in _REDIS_DEPENDENCIES.items():
        url = os.environ.get(variable, "").strip()
        if url:
            pending[name] = _DEPENDENCY_PROBE_POOL.submit(_probe_redis, url)

    completed, unfinished = wait(
        pending.values(), timeout=_DEPENDENCY_PROBE_TIMEOUT_SECONDS
    )
    for name, future in pending.items():
        if future in unfinished:
            checks[name] = {
                "status": "unavailable",
                "reason": "Dependency check timed out.",
            }
            continue
        if future not in completed:
            checks[name] = {
                "status": "unavailable",
                "reason": "Dependency check failed.",
            }
            continue
        try:
            future.result()
        except Exception:
            # Never include driver exceptions: they can contain connection details.
            checks[name] = {
                "status": "unavailable",
                "reason": "Configured dependency could not be reached.",
            }
        else:
            checks[name] = {"status": "ready"}
    return checks


def _model_status(variable: str) -> str:
    configured = os.environ.get(variable)
    if not configured or not configured.strip():
        return "disabled"
    try:
        return (
            "available"
            if Path(configured).expanduser().is_dir()
            else "configured_path_missing"
        )
    except (OSError, ValueError):
        return "configured_path_invalid"


def runtime_health() -> dict[str, Any]:
    """Describe core service readiness without loading optional models or secrets."""
    checks: dict[str, dict[str, Any]] = {}
    for name in ("request.schema.json", "report.schema.json"):
        try:
            schema = json.loads(
                files("grounded").joinpath(name).read_text(encoding="utf-8")
            )
            Draft202012Validator.check_schema(schema)
            checks[name.removesuffix(".schema.json")] = {"status": "ready"}
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, SchemaError):
            checks[name.removesuffix(".schema.json")] = {
                "status": "unavailable",
                "reason": "Packaged schema could not be loaded or validated.",
            }

    store = os.environ.get("GROUNDED_POLICY_STORE_DIR", "").strip()
    policy_database_configured = bool(
        os.environ.get("GROUNDED_POLICY_STORE_DATABASE_URL", "").strip()
    )
    if policy_database_configured:
        store_status = "configured"
    elif not store:
        store_status = "disabled"
    else:
        store_path = Path(store).expanduser()
        store_status = (
            "configured" if store_path.is_absolute() else "invalid_relative_path"
        )

    checks.update(_dependency_checks())
    if store_status == "invalid_relative_path":
        checks["policy_store_filesystem"] = {
            "status": "unavailable",
            "reason": "Configured policy store path must be absolute.",
        }

    core_ready = all(check["status"] == "ready" for check in checks.values())
    optional = {
        "policy_store": store_status,
        "factcg_model": _model_status("GROUNDED_FACTCG_MODEL_DIR"),
        "nli_model": _model_status("GROUNDED_NLI_MODEL_DIR"),
        "qwen3_embedding_model": _model_status("GROUNDED_EMBEDDING_MODEL_DIR"),
        "qwen3_reranker_model": _model_status("GROUNDED_RERANKER_MODEL_DIR"),
        "tier_a_parser_package": "available"
        if importlib.util.find_spec("spacy")
        else "not_installed",
    }
    return {
        "schema_version": "0.1",
        "status": "ready" if core_ready else "unready",
        "service": "grounded-local-api",
        "pipeline_version": PIPELINE_VERSION,
        "production_ready": False,
        "verification": {
            "mode": "conservative_provisional",
            "automatic_verdicts": False,
            "limited_automatic_verdicts": True,
            "automatic_verdict_scope": [
                "exact_policy_echo_v1",
                "exact_duration_subset_v1",
            ],
            "reason": (
                "Only exact policy echoes and one narrowly constrained anchored-duration subset rule can emit "
                "automatic verdicts. Other factual claims abstain because semantic policy binding and evidence "
                "verification are unavailable; this provisional behavior is not production-qualified."
            ),
        },
        "checks": checks,
        "optional_integrations": optional,
    }
