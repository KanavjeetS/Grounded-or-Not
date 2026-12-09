"""Strict structured-data parsing used by the CLI and local API."""

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api_app
from grounded.cli import app as cli_app
from grounded.serialization import load_json, load_yaml


@pytest.mark.parametrize("document", [
    '{"answer":1,"answer":2}',
    '{"nested":{"answer":1,"answer":2}}',
    '{"answer":NaN}',
    '{"answer":Infinity}',
])
def test_load_json_rejects_duplicate_keys_and_nonstandard_constants(document):
    with pytest.raises(ValueError):
        load_json(document)


def test_yaml_rejects_duplicate_keys_at_nested_mapping_depths():
    with pytest.raises(yaml.YAMLError, match="found duplicate key 'answer'"):
        load_yaml("suite:\n  answer: safe\n  answer: unsafe\n")


def test_yaml_merge_key_retains_explicit_override_behavior():
    data = load_yaml("defaults: &defaults\n  threshold: 0.5\noptions:\n  <<: *defaults\n  threshold: 0.8\n")

    assert data["options"] == {"threshold": 0.8}


def test_eval_cli_and_api_reject_duplicate_yaml_keys(tmp_path):
    suite = "name: first\nname: second\npolicy: Example policy\ncases: []\n"
    suite_file = tmp_path / "duplicate.yaml"
    suite_file.write_text(suite, encoding="utf-8")
    cli = CliRunner().invoke(cli_app, ["eval", str(suite_file)])
    api = TestClient(api_app).post("/v1/eval", json={"suite": suite})

    assert cli.exit_code == 2
    assert "duplicate key 'name'" in cli.stderr
    assert "Traceback" not in cli.stderr
    assert api.status_code == 422
    assert "duplicate key 'name'" in api.json()["detail"]


@pytest.mark.parametrize("document", [
    '{"answer": 1, "answer": 2}',
    '{"answer": NaN}',
    '{"answer": Infinity}',
])
def test_validate_cli_rejects_ambiguous_or_nonstandard_json(tmp_path, document):
    report = tmp_path / "invalid.json"
    report.write_text(document, encoding="utf-8")

    result = CliRunner().invoke(cli_app, ["validate", str(report)])

    assert result.exit_code == 2
    assert "Unable to read report:" in result.stderr
    assert "Traceback" not in result.stderr
