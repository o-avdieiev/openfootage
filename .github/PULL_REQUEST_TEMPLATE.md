## What and why

<!-- What does this change, and why? Link the issue: "Closes #123". -->

## How it was tested

<!-- New or changed tests, and any manual check (MCP client, CLI, live run). -->

## Checklist

- [ ] The title follows Conventional Commits (`feat:`, `fix:`, `docs:`, …); breaking changes are marked with `!`.
- [ ] `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy` and `uv run pytest` pass locally.
- [ ] Tests were written first and cover the change.
- [ ] Docs are updated (README, `docs/`, `.env.example`) if behaviour, settings or tool schemas changed.
- [ ] Public identifiers use the `license` spelling.

### For license mapping changes

- [ ] Each changed rule has a golden test built from a real, trimmed record.
- [ ] Links to real examples on the source are included below.
- [ ] `docs/sources/<id>.md` and, if needed, `docs/licensing-model.md` are updated.

### For a new source

- [ ] The contract suite passes, and fixtures are recorded with their origin and date.
- [ ] A live test exists in `tests/live/`.
- [ ] `docs/sources/<id>.md` is written and linked from `docs/sources/README.md`.
