import json

from jsonschema import Draft202012Validator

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
    assert contract["verdict_exit_codes"] == {
        "GROUNDED": 0,
        "PARTIALLY_GROUNDED": 10,
        "POLICY_VIOLATION": 20,
        "NEEDS_REVIEW": 30,
    }
