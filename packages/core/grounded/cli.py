"""Command line access to the sample report."""

import json
from importlib.resources import files
from pathlib import Path

import typer
from jsonschema import Draft202012Validator

app = typer.Typer(no_args_is_help=True)


@app.callback()
def main() -> None:
    """Inspect Grounded reports."""


@app.command()
def sample() -> None:
    """Print the example clearance-item report as JSON."""
    report = json.loads(files("grounded").joinpath("sample_report.json").read_text(encoding="utf-8"))
    typer.echo(json.dumps(report, indent=2))


@app.command()
def validate(path: Path = typer.Argument(exists=True, dir_okay=False, readable=True)) -> None:
    """Validate a saved report against the version 2.0 contract."""
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        typer.echo(f"Unable to read report: {error}", err=True)
        raise typer.Exit(2) from error
    schema = json.loads(files("grounded").joinpath("report.schema.json").read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(report), key=lambda item: list(map(str, item.absolute_path)))
    if errors:
        for error in errors:
            location = ".".join(map(str, error.absolute_path)) or "report"
            typer.echo(f"{location}: {error.message}", err=True)
        raise typer.Exit(2)
    typer.echo("Report is valid against schema 2.0.")


if __name__ == "__main__":
    app()
