"""Generate the machine-readable CLI interface from the registered Typer commands."""

import argparse
import json
from pathlib import Path
from types import UnionType
from typing import Any, Union, cast, get_args, get_origin

from click.core import Group
from typer.core import TyperArgument
from typer.main import get_command

from grounded.ci_output import EXIT_CODES
from grounded.cli import app


ROOT = Path(__file__).resolve().parents[3]
OUTPUT = ROOT / "schemas" / "cli-interface.json"
PACKAGE_OUTPUT = Path(__file__).with_name("cli-interface.json")
SCHEMA_OUTPUT = ROOT / "schemas" / "cli-interface.schema.json"
PACKAGE_SCHEMA_OUTPUT = Path(__file__).with_name("cli-interface.schema.json")

COMMAND_EXIT_CODES: dict[str, dict[str, int]] = {
    "sample": {"success": 0},
    "doctor": {"ready": 0, "runtime_failure": 3},
    "interface": {"success": 0, "runtime_failure": 3},
    "impact-review-prune": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "impact-review-holds": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "impact-review-hold-audit": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "impact-review-retention-audit": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "verify-impact-review-audit": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "impact-review-hold": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "impact-review-hold-release": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "serve": {"success": 0, "runtime_failure": 3},
    "check": {**EXIT_CODES, "invalid_input": 2},
    "review-snapshot": {"needs_review": 30, "invalid_input": 2, "runtime_failure": 3},
    "review-models": {"needs_review": 30, "invalid_input": 2},
    "replay": {"matched": 0, "mismatch": 10, "invalid_input": 2, "runtime_failure": 3},
    "compile": {"success": 0, "invalid_input": 2},
    "compile-s3": {"success": 0, "invalid_input": 2},
    "compile-git": {"success": 0, "invalid_input": 2},
    "compile-zendesk": {"success": 0, "invalid_input": 2},
    "compile-freshdesk": {"success": 0, "invalid_input": 2},
    "compile-intercom": {"success": 0, "invalid_input": 2},
    "zendesk-login": {"success": 0, "invalid_input": 2},
    "zendesk-logout": {"success": 0, "invalid_input": 2},
    "adjust-clause-span": {"success": 0, "invalid_input": 2},
    "diff": {"success": 0, "invalid_input": 2},
    "validate-rules": {"valid": 0, "invalid": 2},
    "approval-message": {"success": 0, "invalid_input": 2},
    "publish": {"success": 0, "failed_tests": 10, "invalid_input": 2},
    "verify-publication": {"success": 0, "invalid_input": 2},
    "prove-publication": {"success": 0, "invalid_input": 2},
    "verify-proof": {"success": 0, "invalid_input": 2},
    "install-publication": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "activate-publication": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "inspect-policy-store": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "backup-policy-store": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "anchor-policy-store": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "verify-policy-store-anchor": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "restore-policy-store": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "verify-policy-store-backup": {"success": 0, "invalid_input": 2},
    "resolve-publication": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "diagnose-published-claim": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "diagnose-published-phrase": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "analyze-rules": {"success": 0, "invalid_input": 2},
    "inspect-evidence": {"success": 0, "invalid_input": 2},
    "index": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "search": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "analyze-action": {"success": 0, "invalid_input": 2},
    "diagnose-claim": {"success": 0, "invalid_input": 2},
    "generate-policy-tests": {"success": 0, "invalid_input": 2},
    "run-policy-tests": {"success": 0, "failed_tests": 10, "invalid_input": 2},
    "score-ensemble": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "compare-duration": {"success": 0, "invalid_input": 2},
    "score-support": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "benchmark-nli": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "benchmark-factcg": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "compare-reviews": {"success": 0, "invalid_input": 2},
    "adjudicate-reviews": {"success": 0, "invalid_input": 2},
    "verify-adjudication": {"success": 0, "invalid_input": 2},
    "compile-review-eval": {"success": 0, "invalid_input": 2},
    "validate-review-dataset": {"success": 0, "invalid_input": 2},
    "validate-eval-splits": {"success": 0, "invalid_input": 2, "failed_evaluation_gate": 10},
    "eval": {"success": 0, "invalid_input": 2, "failed_or_skipped_cases": 10, "runtime_failure": 3},
    "eval-retrieval": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "validate": {"valid": 0, "invalid": 2},
    "batch-submit": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "batch-list": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "batch-show": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "batch-cancel": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
    "batch-delete": {"success": 0, "invalid_input": 2, "runtime_failure": 3},
}

OPTION_CHOICES: dict[str, dict[str, list[str]]] = {
    "index": {"engine": ["qdrant-edge", "sqlite"]},
    "check": {
        "format": ["json", "table", "junit", "sarif"],
        "fail_on": ["violation", "partial", "review"],
    },
    "diff": {"format": ["json", "table"]},
    "eval": {"format": ["json", "table", "junit"]},
}


def _python_type_names(annotation: Any) -> list[str]:
    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        return sorted({name for item in get_args(annotation) if item is not type(None)
                       for name in _python_type_names(item)})
    if origin in (list, tuple, set):
        return sorted({name for item in get_args(annotation) if item is not Ellipsis
                       for name in _python_type_names(item)})
    if annotation is Path:
        return ["path"]
    if annotation is bool:
        return ["boolean"]
    if annotation is int:
        return ["integer"]
    if annotation is float:
        return ["number"]
    if annotation is str:
        return ["string"]
    return ["object"]


def _parameter_contract(command_name: str, parameter: Any) -> dict[str, Any]:
    annotation = getattr(getattr(parameter, "type_descriptor", None), "annotation", None)
    flags = list(getattr(parameter, "opts", []))
    flags.extend(getattr(parameter, "secondary_opts", []))
    entry: dict[str, Any] = {
        "name": parameter.name,
        "kind": "argument" if isinstance(parameter, TyperArgument) else "option",
        "flags": flags,
        "python_types": _python_type_names(annotation),
        "required": bool(parameter.required),
        "multiple": bool(getattr(parameter, "multiple", False)),
        "help": getattr(parameter, "help", None),
    }
    constraints: dict[str, Any] = {}
    minimum = getattr(parameter, "min", None)
    maximum = getattr(parameter, "max", None)
    if minimum is not None:
        constraints["minimum"] = minimum
    if maximum is not None:
        constraints["maximum"] = maximum
    choices = OPTION_CHOICES.get(command_name, {}).get(parameter.name)
    if choices is not None:
        constraints["choices"] = choices
    if Path in (annotation, *get_args(annotation)):
        info = getattr(getattr(parameter, "type_descriptor", None), "parameter_info", None)
        constraints["path"] = {
            field: bool(getattr(info, field, default))
            for field, default in (
                ("exists", False), ("file_okay", True), ("dir_okay", True),
                ("readable", True), ("writable", False),
            )
        }
    if constraints:
        entry["constraints"] = constraints
    default = getattr(parameter, "default", None)
    if default is None or isinstance(default, (str, bool, int, float)):
        entry["default"] = default
    return entry


def build_contract() -> dict[str, Any]:
    """Reflect registered command and parameter metadata into a stable JSON object."""
    command_group = cast(Group, get_command(app))
    commands: list[dict[str, Any]] = []
    for name, command in command_group.commands.items():
        parameters = [_parameter_contract(name, parameter) for parameter in command.params]
        commands.append({
            "name": name,
            "help": command.help or "",
            "parameters": parameters,
            "exit_codes": COMMAND_EXIT_CODES[name],
        })
    return {
        "spec_version": "1.14.0",
        "program": "grounded",
        "global_parameters": [_parameter_contract("global", parameter) for parameter in command_group.params],
        "help_flags": ["--help"],
        "shared_exit_codes": {"usage_or_input_error": 2, "runtime_or_dependency_error": 3},
        "verdict_exit_codes": dict(EXIT_CODES),
        "commands": commands,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if the committed contract is stale.")
    args = parser.parse_args()
    rendered = json.dumps(build_contract(), ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    if args.check:
        contract_files = (OUTPUT, PACKAGE_OUTPUT)
        schema_matches = (
            SCHEMA_OUTPUT.is_file()
            and PACKAGE_SCHEMA_OUTPUT.is_file()
            and SCHEMA_OUTPUT.read_bytes() == PACKAGE_SCHEMA_OUTPUT.read_bytes()
        )
        if any(not path.is_file() or path.read_text(encoding="utf-8") != rendered for path in contract_files) or not schema_matches:
            print("CLI interface artifacts are stale; run python scripts/generate_cli_contract.py")
            return 1
        return 0
    for path in (OUTPUT, PACKAGE_OUTPUT):
        path.write_text(rendered, encoding="utf-8", newline="\n")
    return 0
