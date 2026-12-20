# Contributing to openfootage

Thanks for helping. Bug reports, new sources, better license mappings and documentation fixes are all welcome.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately as described in [SECURITY.md](SECURITY.md), not in public issues.

## Ways to contribute

- **Report a bug** with the [bug form](https://github.com/o-avdieiev/openfootage/issues/new?template=bug.yml). Include the tool or command, the arguments, and the `warnings` from the output.
- **Report a wrong license.** Use the bug form and link the item's page on the source. Wrong license data is the most valuable bug you can report.
- **Request a source** with the [new source form](https://github.com/o-avdieiev/openfootage/issues/new?template=new-source.yml) before you write a provider.
- **Suggest a feature** with the [feature form](https://github.com/o-avdieiev/openfootage/issues/new?template=feature.yml).
- **Fix something**: issues labelled `good first issue` are a good start. For anything larger than a small fix, open an issue first so we can agree on the approach.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Git. uv installs the right Python for you.

```bash
git clone https://github.com/o-avdieiev/openfootage.git
cd openfootage
uv sync --locked
uv run openfootage --help
```

Optional: `uvx pre-commit install` runs ruff, formatting and lockfile checks before each commit. A `Makefile` offers shortcuts (`make check`, `make test`), but every command below works without `make`, including on Windows.

To try your working copy in an MCP client, point the client at it:

```bash
claude mcp add --transport stdio openfootage-dev -- uv run --directory /path/to/openfootage openfootage serve
```

## Checks

Run these before you push; CI runs the same ones on Python 3.11–3.14 (Ubuntu) and 3.13 (macOS, Windows):

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

`uv run pytest` runs the offline suite with coverage (at least 85% overall; `licenses.py` and `cursor.py` need 100% branch coverage). Tests that call the real APIs are marked `live` and are skipped by default; run them with `uv run pytest -m live --no-cov`. They also run nightly in CI.

## Code conventions

- Python 3.11+, typed throughout. mypy runs in strict mode. Do not use `Any`; at the boundary where raw JSON is parsed, use `object` or `pydantic.JsonValue` and validate immediately.
- Pydantic v2 models: domain models are strict and frozen; raw API responses are parsed into private wire models with `extra="ignore"`.
- Ruff with a line length of 140. No `print` outside the CLI. Every `type: ignore` carries an error code and a reason.
- Comments explain *why*, not *what*.
- Spell every identifier, field, flag and JSON key `license`. British "licence" is fine in prose only.
- The core (`service.py`, `ranking.py`, `cursor.py`) never branches on a provider's name. Source-specific behaviour belongs in the provider module or in `ProviderInfo`.
- Errors use `ErrorCode` and the message table in `errors.py`. Messages are written for the calling model: say what went wrong and what to do next.
- Logs go to stderr through `logging`. Never log secrets; use `redact.py`.
- No speculative abstractions. Add a hook when the second real use appears.

## Tests

- Write the test first, watch it fail, then implement.
- Unit tests run offline with [respx](https://lundberg.github.io/respx/) and recorded fixtures (see [tests/fixtures/README.md](tests/fixtures/README.md)).
- License rules get golden tests: an input record and the exact expected `License`.
- Changes to tool schemas update the `tools/list` snapshot on purpose; review the snapshot diff.

## Adding a source

Read [docs/adding-a-provider.md](docs/adding-a-provider.md). In short: one module in `src/openfootage/providers/` that exports `PROVIDER` (built-ins are discovered, so no shared file changes), fixtures, a test class that subclasses the contract suite, a live test, and a `docs/sources/<id>.md` page linked from [docs/sources/README.md](docs/sources/README.md).

## Commits and pull requests

- One topic per pull request, against `main`.
- Use [Conventional Commits](https://www.conventionalcommits.org): `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `ci:`, `chore:`. Mark breaking changes with `!` (`feat!: …`) or a `BREAKING CHANGE:` footer. Releases and the changelog are generated from these messages.
- Fill in the pull request template, including how you tested and, for license changes, links to real examples.
- Keep CI green. A maintainer reviews every pull request; changes to license mappings need a second look and good evidence.

## License

By contributing, you agree that your contributions are licensed under the [Apache License 2.0](LICENSE), the license of this project.
