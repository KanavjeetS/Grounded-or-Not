"""Read-only diagnostics for the local Grounded service."""

import importlib.util
import json
import os
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from grounded.verifier import PIPELINE_VERSION


def _model_status(variable: str) -> str:
    configured = os.environ.get(variable)
    if not configured or not configured.strip():
        return "disabled"
    try:
        return "available" if Path(configured).expanduser().is_dir() else "configured_path_missing"
    except (OSError, ValueError):
        return "configured_path_invalid"


def runtime_health() -> dict[str, Any]:
    """Describe core service readiness without loading optional models or secrets."""
    checks: dict[str, dict[str, Any]] = {}
    for name in ("request.schema.json", "report.schema.json"):
        try:
            schema = json.loads(files("grounded").joinpath(name).read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)
            checks[name.removesuffix(".schema.json")] = {"status": "ready"}
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, SchemaError):
            checks[name.removesuffix(".schema.json")] = {
                "status": "unavailable", "reason": "Packaged schema could not be loaded or validated."
            }

    store = os.environ.get("GROUNDED_POLICY_STORE_DIR")
    if not store:
        store_status = "disabled"
    else:
        store_path = Path(store).expanduser()
        store_status = "configured" if store_path.is_absolute() else "invalid_relative_path"

    core_ready = all(check["status"] == "ready" for check in checks.values())
    optional = {
        "policy_store": store_status,
        "factcg_model": _model_status("GROUNDED_FACTCG_MODEL_DIR"),
        "nli_model": _model_status("GROUNDED_NLI_MODEL_DIR"),
        "qwen3_embedding_model": _model_status("GROUNDED_EMBEDDING_MODEL_DIR"),
        "qwen3_reranker_model": _model_status("GROUNDED_RERANKER_MODEL_DIR"),
        "tier_a_parser_package": "available" if importlib.util.find_spec("spacy") else "not_installed",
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
            "automatic_verdict_scope": ["exact_policy_echo_v1", "exact_duration_subset_v1"],
            "reason": (
                "By default, only exact policy echoes and one narrowly constrained anchored-duration subset rule can emit "
                "automatic verdicts. An opt-in lexical screen can additionally flag contradictions or unsupported "
                "claims but cannot add support. Independent real-world policy validation and model-based evidence "
                "verification are unavailable; this provisional behavior is not production-qualified."
            ),
        },
        "checks": checks,
        "optional_integrations": optional,
    }
