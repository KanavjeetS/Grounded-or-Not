"""Command line access to the sample report."""

import json
from importlib.resources import files

import typer

app = typer.Typer(no_args_is_help=True)


@app.callback()
def main() -> None:
    """Inspect Grounded reports."""


@app.command()
def sample() -> None:
    """Print the example clearance-item report as JSON."""
    report = json.loads(files("grounded").joinpath("sample_report.json").read_text(encoding="utf-8"))
    typer.echo(json.dumps(report, indent=2))


if __name__ == "__main__":
    app()
