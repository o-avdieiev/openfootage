# ADR 0001: Provider protocol and registry

Status: accepted (v0.1)

## Context

openfootage searches several archives whose APIs differ in paging (offsets, page numbers), error behaviour (errors served with HTTP 200), deep-paging caps, metadata (some return no duration or resolution in search) and, above all, how they express rights. We want:

- adding a source to be a small, reviewable change that cannot break the others;
- the core (service, ranking, cursor) to stay free of per-source special cases;
- third parties to be able to ship sources without forking;
- a misbehaving source to cost one warning, never the whole search or the server.

## Decision

1. **A structural `Protocol`, not a base class.** A provider is any class constructed with `(http, settings)` that exposes `info: ProviderInfo` and three async methods: `search(ProviderSearch) -> ProviderPage`, `details(clip_id) -> ClipDetails` and `resolve_download(clip_id, rendition) -> DownloadTarget`. Shared behaviour lives in plain helper functions in `providers/base.py` (`validate_clip_id`, `pick_rendition`, `fetch_page_window`), so a provider uses only what it needs.
2. **Declare, don't branch.** Everything the core needs to know about a source is declared in `ProviderInfo`: identity and terms, `requires_key`, `default_enabled`, paging kind, `max_page_size`, `max_offset`, server-side filters, politeness (`max_concurrency`, `min_interval_s`, `timeout_s`), `download_host_suffixes` and `clip_id_pattern`. A test checks that `service.py`, `ranking.py` and `cursor.py` never mention a built-in provider id.
3. **Offset windows.** The service asks each provider for a window `(offset, size)` in the provider's native result order. Page-based APIs map a window to at most two native pages with `fetch_page_window`. A provider reports `native_count` (native results covered by the window, including any it dropped) and `exhausted`; it never infers either from the number of clips. See [ADR 0002](0002-pagination-cursor.md).
4. **One registration mechanism per audience.** Built-ins are an explicit tuple, `BUILTIN_PROVIDERS`, in `providers/__init__.py`: one line per provider, checked by mypy. Third parties use the `openfootage.providers` entry-point group. There is no filesystem auto-discovery. *Superseded in v0.3 by [ADR 0003](0003-media-types.md): built-ins are discovered from a module-level `PROVIDER` export, so parallel provider work never edits a shared file; a test fails on a module without the export.*
5. **Versioned and fail-safe loading.** `PROTOCOL_VERSION = 1`. An external provider that fails to import, has no valid `ProviderInfo`, declares another protocol version, or reuses an id is skipped with a `provider_load_failed` warning in `list_sources`. Built-ins win id clashes. `OPENFOOTAGE_DISABLE_EXTERNAL_PROVIDERS=1` turns entry points off. Every hit carries `origin` (`builtin` or `external`).
6. **Failures are data.** Providers raise `ProviderError` with an `ErrorCode`; the service turns any provider exception or timeout into a `SourceWarning` for that source.
7. **A shared contract suite** (`tests/providers/contract.py`) that every built-in provider passes and third parties can copy.

## Consequences

- A new built-in source touches one module, one tuple line, its fixtures, its tests and its docs page. Provider changes merge independently.
- Anything a new source needs from the core must first become a `ProviderInfo` field, which keeps the core generic but makes such changes deliberate.
- Third-party license claims are visibly marked as `external`.
- The protocol is part of the public surface; changing it means bumping `PROTOCOL_VERSION`.
- The contract suite is not shipped in the wheel in v0.1, so external packages copy it.

## Alternatives considered

- **Abstract base class with template methods.** Rejected: inheritance couples providers to core internals, and a protocol plus helper functions is simpler to test.
- **Auto-discovering modules in `providers/`.** Rejected: implicit, invisible to the type checker, and it makes a typo a silent no-op.
- **A generic plugin framework.** Rejected: entry points are the standard Python mechanism and need no extra dependency.
- **Letting providers choose page tokens and ranking themselves.** Rejected: a common offset model is what makes cross-source pagination and fusion deterministic.
