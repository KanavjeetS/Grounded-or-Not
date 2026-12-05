"""Command line access to the sample report."""

import json
from importlib.resources import files
from pathlib import Path

import typer
from jsonschema import Draft202012Validator

from grounded.verifier import verify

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
def check(
    policy: Path = typer.Option(..., exists=True, dir_okay=False, readable=True, help="UTF-8 policy text file."),
    answer: Path = typer.Option(..., exists=True, dir_okay=False, readable=True, help="UTF-8 answer text file."),
    question: Path = typer.Option(None, exists=True, dir_okay=False, readable=True, help="Optional UTF-8 question text file."),
    format: str = typer.Option("json", "--format", help="Output format: json or table."),
) -> None:
    """Check an answer and return a review report."""
    if format not in {"json", "table"}:
        typer.echo("Format must be json or table.", err=True)
        raise typer.Exit(2)
    try:
        policy_text = policy.read_text(encoding="utf-8")
        answer_text = answer.read_text(encoding="utf-8")
        question_text = question.read_text(encoding="utf-8") if question else ""
        report = verify(answer_text, policy_text, question_text)
    except (OSError, UnicodeError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    if format == "json":
        typer.echo(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        typer.echo(f"Verdict: {report['answer_verdict']}")
        typer.echo(f"Claim: {report['claims'][0]['verdict']}")
        typer.echo(report["claims"][0]["no_evidence_reason"])
    raise typer.Exit(30)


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
