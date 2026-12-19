"""Command-line interface. Placeholder until the CLI commands land; keeps the console script importable."""

import typer

app = typer.Typer(name="openfootage", no_args_is_help=True, add_completion=False)


@app.callback()
def _root() -> None:
    """Search openly licensed and public-domain video footage."""


def main() -> None:
    app()
