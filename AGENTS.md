# Instructions for AI coding agents

This is the single instructions file for AI coding agents working on openfootage. There is no separate `CLAUDE.md` or per-tool rules file; read this one, then [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/architecture.md](docs/architecture.md).

## Project in one paragraph

openfootage is an MCP server and CLI that searches openly licensed and public-domain video and still images across several archives and reports a structured, conservative license for every result. `server.py` and `cli.py` are thin front ends over `FootageService` (`service.py`). Each archive is one provider module in `src/openfootage/providers/`. License normalisation lives in `licenses.py` and is the core value of the project.

## Conventions

- Python ≥ 3.11 (develop on 3.13). uv and hatchling, src layout.
- MCP: the official `mcp>=2.4,<3` SDK with `MCPServer`; stdio transport only.
- HTTP: `httpx` async, through the shared `HttpClient` in `http.py` (User-Agent, politeness, retries with jitter and `Retry-After`, native-request cache, safe redirects). Never create another client.
- Models: Pydantic v2. Domain and output models are strict and frozen with `extra="forbid"`; input models are validated in JSON mode with `strict=True`; raw API responses go into private wire models with `extra="ignore"`.
- Settings: pydantic-settings with the `OPENFOOTAGE_` prefix. Every setting appears in `.env.example` and in the README's configuration table (a test checks both).
- CLI: Typer, tables via rich, `--json` prints the same structure as the MCP tool.
- Lint and types: ruff (line length 140), mypy strict. **No `Any`**: use `object` or `pydantic.JsonValue` only at the provider parsing boundary and validate immediately. Every `type: ignore` has an error code and a reason.
- Tests: pytest with anyio, respx with recorded fixtures, inline-snapshot for `tools/list`. Write the failing test first. Coverage ≥ 85% overall, 100% branch on `licenses.py` and `cursor.py`.
- Errors: the `ErrorCode` enum and the `ERROR_SPECS` table in `errors.py`; messages are written for the calling model. A failing source becomes a `SourceWarning`, never a failed search.
- Logging: stdlib `logging` to **stderr only**; stdout carries the MCP protocol. Redact secrets with `redact.py`.
- Comments explain *why*, never *what*. No speculative abstraction.
- **The core never branches on a provider's name.** Source-specific behaviour is declared in `ProviderInfo` or lives in the provider module.
- **Spelling:** every public identifier (fields, enum values, parameters, CLI flags, JSON keys, module names) uses `license`. "licence" is allowed only in prose.
- Commits: Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `ci:`, `chore:`); one topic per pull request into `main`.

## Commands

```bash
uv sync --locked
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest                 # offline suite with coverage gates
uv run pytest -m live --no-cov  # real APIs; only when asked
```

All four checks must pass before you call a task done.

## Rules for license code

- Unknown stays unknown. Never default a flag to permissive; `None` is a valid answer.
- Build every `License` with `licenses.build_license` or `licenses.unknown_license`; never set flags by hand.
- Any change to a mapping needs a golden test with a real (trimmed) record and a note in `docs/sources/<id>.md`.
- Do not widen what a source counts as public domain without evidence linked in the pull request.

## Rules for providers

Follow [docs/adding-a-provider.md](docs/adding-a-provider.md). Never drop native results (use `unusable_reason`), never return an empty page for an error, keep `native_count` honest, make no per-item requests during search, and pass the contract suite in `tests/providers/contract.py`.

## Boundaries

- Do not add dependencies, change `pyproject.toml`/`uv.lock`, or edit CI and release workflows unless the task asks for it.
- Do not record fixtures with personal data or API keys in them.
- Do not hand-edit `CHANGELOG.md`; release-please generates it.
- Do not print to stdout outside the CLI.
