"""Every public CLI command rejects malformed invocation syntax consistently."""

import pytest
from typer.testing import CliRunner

from grounded.cli import app
from grounded.cli_contract import build_contract


COMMANDS = build_contract()["commands"]


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: command["name"])
def test_each_command_rejects_unknown_option(command):
    result = CliRunner().invoke(app, [command["name"], "--definitely-invalid-option"])

    assert result.exit_code == 2
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    "command",
    [command for command in COMMANDS if any(parameter["required"] for parameter in command["parameters"])],
    ids=lambda command: command["name"],
)
def test_each_command_rejects_missing_required_arguments(command):
    result = CliRunner().invoke(app, [command["name"]])

    assert result.exit_code == 2
    assert "Traceback" not in result.stderr
