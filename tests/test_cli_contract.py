import json
from importlib.metadata import version
from importlib.resources import files

from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from grounded.cli import app
from grounded.cli_contract import ROOT, build_contract


def test_cli_contract_matches_registered_commands_and_schema():
    contract_path = ROOT / "schemas" / "cli-interface.json"
    schema_path = ROOT / "schemas" / "cli-interface.schema.json"
    contract = build_contract()
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    committed = json.loads(contract_path.read_text(encoding="utf-8"))

    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(contract)
    assert committed == contract
    names = [command["name"] for command in contract["commands"]]
    assert len(names) == len(set(names))
    assert contract["spec_version"] == "1.11.0"
    assert "--version" in [
        flag for parameter in contract["global_parameters"] for flag in parameter["flags"]
    ]
    assert contract["help_flags"] == ["--help"]
    assert contract["verdict_exit_codes"] == {
        "GROUNDED": 0,
        "PARTIALLY_GROUNDED": 10,
        "POLICY_VIOLATION": 20,
        "NEEDS_REVIEW": 30,
    }


def test_cli_contract_exposes_value_ranges_choices_and_path_rules():
    commands = {command["name"]: command for command in build_contract()["commands"]}

    def parameter(command_name, parameter_name):
        return next(item for item in commands[command_name]["parameters"] if item["name"] == parameter_name)

    assert parameter("check", "format")["constraints"]["choices"] == ["json", "table", "junit", "sarif"]
    assert parameter("index", "engine")["constraints"]["choices"] == ["qdrant-edge", "sqlite"]
    assert parameter("check", "fail_on")["constraints"]["choices"] == ["violation", "partial", "review"]
    assert parameter("search", "limit")["constraints"] == {"minimum": 1, "maximum": 1000}
    assert parameter("benchmark-factcg", "threshold")["constraints"] == {"minimum": 0, "maximum": 1}
    assert parameter("serve", "port")["constraints"] == {"minimum": 1, "maximum": 65535}
    assert parameter("serve", "host")["default"] == "127.0.0.1"
    assert parameter("inspect-evidence", "clause")["python_types"] == ["string"]
    assert parameter("inspect-evidence", "clause")["multiple"] is True
    assert parameter("check", "policy")["constraints"]["path"] == {
        "exists": True, "file_okay": True, "dir_okay": False, "readable": True, "writable": False
    }


def test_cli_version_flag_prints_installed_package_version():
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout == f"grounded-or-not {version('grounded-or-not')}\n"


def test_interface_command_prints_the_packaged_cli_contract():
    package_contract = files("grounded").joinpath("cli-interface.json").read_text(encoding="utf-8")
    result = CliRunner().invoke(app, ["interface"])

    assert result.exit_code == 0
    assert result.stdout == package_contract
    assert json.loads(result.stdout) == build_contract()


def test_doctor_command_reports_readiness_without_loading_optional_models():
    result = CliRunner().invoke(app, ["doctor"])

    assert result.exit_code == 0
    body = json.loads(result.stdout)
    assert body["status"] == "ready"
    assert body["production_ready"] is False
    assert body["verification"]["automatic_verdicts"] is False
