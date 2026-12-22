# Architecture

openfootage is a small Python package with two thin front ends (an MCP server and a CLI) over one service. Everything specific to an archive lives in a provider module; the core never branches on a provider's name. Items are videos or still images (`MediaType`); see [ADR 0003](adr/0003-media-types.md).

```
MCP server (stdio)          CLI (Typer)
        \                     /
         FootageService                lanes (source x media type), deadline, filter, dedupe, rank, paginate, download
        /      |        \        \
 registry   cursor.py  ranking.py  cache.py (TTL, byte-bounded, native requests)
 (discovered built-ins + entry points)
        |
 providers/<id>.py, one module per archive, each exporting PROVIDER
        |                           \
 licenses.py (normalise,             download.py (safe writes + .license.json sidecar)
 caveats, attribution)
        |
 http.py: one shared httpx.AsyncClient (User-Agent, retries with jitter and Retry-After,
          per-provider politeness, manual redirects with a host allowlist, secret redaction)
```

## Modules

| Module | Role |
|---|---|
| `server.py` | MCP tools over stdio. Translates arguments to `FootageService` calls and errors to `ToolError`. |
| `cli.py` | Typer commands (`sources`, `search`, `details`, `download`, `serve`). Tables or `--json`. |
| `service.py` | `FootageService`: runs searches in parallel, applies the deadline, classifies, dedupes, ranks and paginates; wires `details` and `download`. |
| `registry.py` | Loads built-in providers and `openfootage.providers` entry points (protocol 1 or 2), decides which are enabled and why not, and resolves sources per requested media type. |
| `providers/__init__.py` | Discovers built-in providers: every module except `base` and `_*` exports `PROVIDER: Final[ProviderFactory]`; `BUILTIN_PROVIDERS` is that list sorted by id. |
| `providers/base.py` | The `Provider` protocol, `ProviderInfo` (with `media_types`), request and page models, and shared helpers (`validate_clip_id`, `pick_rendition`, `fetch_page_window`, `supported_media_types`). |
| `providers/<id>.py` | One module per archive: wire models, search mapping per media type, license mapping, details and renditions. |
| `licenses.py` | Pure license normalisation; see [licensing-model.md](licensing-model.md). |
| `ranking.py` | License and metadata filters, dedupe, reciprocal-rank fusion with a BM25 tiebreak. |
| `cursor.py` | The opaque pagination cursor; see [ADR 0002](adr/0002-pagination-cursor.md). |
| `download.py` | Safe file names and paths, content checks, atomic writes, the `.license.json` sidecar, idempotency. |
| `http.py` | Shared HTTP client, politeness, retries, the native-request cache, safe redirects for downloads. |
| `cache.py` | In-memory TTL cache bounded by bytes. |
| `models.py` | Shared Pydantic models: `Clip`, `License`, `Rendition`, `SearchHit`, `SearchResult`, `DownloadResult`, … |
| `errors.py` | `ErrorCode`, the message table, `SourceWarning`, `OpenFootageError`, `ProviderError`. |
| `config.py` | `Settings`, read from `OPENFOOTAGE_*` environment variables. |
| `redact.py` | Removes secret query values (`key`, `api_key`, `apikey`, `token`, `access_token`, `wskey`, `x-api-key`, `client_id`, `client_secret`) from URLs and text. Imports nothing internal. |

## Search flow

1. `registry.resolve_sources` picks the enabled sources that support at least one requested media type (`media_types`, default `["video"]`), or checks the requested ones (`UNKNOWN_SOURCE`, `SOURCE_DISABLED`, and `INVALID_ARGUMENT` "source 'x' has no image results").
2. Lanes: one per (source, media type) that the query asks for and the provider supports. A lane's cursor key is the source id for video (so v0.2 cursors stay valid) and `source:image` otherwise. The cursor is decoded and checked against a hash of the query, filters and sources (fields added in v0.3 enter the hash only when they differ from their defaults), or a fresh one is made.
3. Each lane that is not done gets its own task with `size = min(max_page_size, limit)` starting at its consumed offset; the request carries `media_type` and `commercial_only`, and duration filters only on video lanes. Lanes of one provider share its politeness bucket. Each HTTP request has the per-source timeout (`OPENFOOTAGE_PROVIDER_TIMEOUT_S` or `ProviderInfo.timeout_s`), so a search can still make its second page request and retries; the tasks themselves are bounded only by one overall deadline (`OPENFOOTAGE_SEARCH_DEADLINE_S`); sources still running then become `DEADLINE_EXCEEDED` warnings.
4. A provider error, timeout or bug becomes a `SourceWarning` for that source (lane) only. The other lanes' results are still returned.
5. Every item is classified: unusable, or of another media type than its lane → `filtered`; flagged `ai_generated` while `exclude_ai_generated` (default true) → `filtered`; license filters (`commercial_only`, `include_unknown`, `min_confidence`); then metadata filters (`min_height`, `min_width`, `orientation` for every item; `min_duration_s`, `max_duration_s` for video only; `strict_filters`). A known value that fails hides the item; an unknown value passes and is listed in `unverified_filters`. Orientation comes from width/height: square is an aspect ratio within 0.9-1.1.
6. Visible items are deduped, never across media types (videos: same normalised title and durations within 1 s; images: only with an identity, that is the same source and id, or two sources giving the same landing page and no differing aspect ratio; a page that one source lists for several images identifies none; a shared title is never enough; the higher confidence wins) and ranked by reciprocal-rank fusion over each lane's native rank (`Σ 1/(60 + rank)`), with BM25 over title and description only as a tiebreak, then `(source, clip_id)`.
7. The top `limit` are emitted. Each lane's offset advances past the prefix of its window that was emitted, hidden or deduped, so outranked items come back on the next page. `hidden` counts every consumed hidden item exactly once.

Search never calls per-item detail endpoints. Ranking is per page, not a global order across pages, and dedupe across pages is best-effort.

## Details and downloads

`get_clip_details` validates the clip id against the provider's `clip_id_pattern` (and rejects `.`, `..`, slashes, control characters and their percent-encoded forms for every provider), then asks the provider. Clip ids are unique across a provider's media types, so the provider infers the type from the id (`photo-123` and `image-123` style prefixes where native ids collide).

`download_clip` resolves `best`/`smallest` to a concrete rendition id through the provider (for images both choose among web-renderable containers, jpg/png/webp/gif/avif; TIFF and SVG are downloaded only by explicit id), checks whether the same rendition is already on disk (file plus sidecar with matching rendition and SHA-256; such a file is returned with the clip's current licence, and its sidecar is rewritten with `license_checked_at` when the licence changed), and otherwise streams it:

- every redirect hop must be HTTPS and on the provider's `download_host_suffixes`, or under one of its `download_redirect_prefixes` (one bucket on shared storage);
- request headers a provider needs go only to the host of the target URL and are dropped on a redirect to another host;
- the content checks follow the clip's media type. Video: `Content-Type` must be video-like and the first bytes must match a known video signature (MP4/MOV, WebM/MKV, Ogg, MPEG-PS/TS, AVI) and no image signature. Image: `image/*` or `application/octet-stream`, and the first bytes must be JPEG, PNG, GIF, WebP, TIFF or AVIF (an `ftyp` box with an `avif`/`avis` brand, so an MP4 never passes), or SVG declared as `image/svg+xml` whose first non-BOM, non-whitespace bytes within 512 bytes open `<?xml` or `<svg`. openfootage never parses or executes SVG; use it through an `<img>`-style element and never inline untrusted SVG;
- the size is capped by `Content-Length` and while streaming (`OPENFOOTAGE_MAX_DOWNLOAD_BYTES` for video, `OPENFOOTAGE_MAX_IMAGE_BYTES` for images);
- a source checksum (`md5:`, `sha1:`, `sha256:`) is verified;
- the file goes to a temp file in the same directory and is renamed atomically; the sidecar (`openfootage.sidecar/2`, with `media_type`; `/1` sidecars are still recognised as video) is written after it, and if that fails the media file is removed.

File names are `<source>-<sha1(clip_id + "\0" + rendition_id)[:12]>-<slug>.<ext>`, with an ASCII slug of at most 60 characters, a whitelisted extension (otherwise `.bin`), Windows-reserved names stripped, a total path of at most 200 characters, and a resolved path that must stay inside the download root.

## Networking

- One shared `httpx.AsyncClient` per server or CLI process, with `follow_redirects=False`.
- User-Agent: `openfootage/<version> (+https://github.com/o-avdieiev/openfootage)`, plus `; <OPENFOOTAGE_CONTACT>` when set.
- Politeness per provider from `ProviderInfo`: `max_concurrency`, `min_interval_s`, `timeout_s`.
- Retries: on 429, 502, 503, 504 and connection errors, with exponential backoff and full jitter. `Retry-After` is honoured unless it runs past the deadline, which gives `RATE_LIMITED`.
- Cache: native requests are cached in memory (key: provider id, URL and sorted query parameters, redacted; a POST adds a SHA-256 digest of its canonical JSON body). Providers pass an `accept` check, so an error served with HTTP 200 is never cached and is retried like a 503. Errors are not cached. A provider can set a per-request `cache_ttl_s`: `0` never caches (sources whose terms forbid storing responses, such as NARA), a longer TTL follows a source's own caching rule (Pixabay asks for 24 h). With `OPENFOOTAGE_CACHE_TTL_S=0` nothing is cached, whatever the provider asks.
- `HttpClient.get_json` and `HttpClient.post_json` (for JSON-body search APIs) share politeness, retries, `accept` and the cache. Both take optional `headers`, sent with the request but never logged and never part of the cache key. `HttpClient.post_form` posts a form body (OAuth client-credentials token requests); it is never cached and neither its body nor its answer is logged.
- API keys: the keyed built-in sources read their keys from `SecretStr` settings through `Settings.api_key(env_var)`; third-party providers can name any environment variable. Keys travel in a header or a query parameter on the redaction list (`key`, `api_key`, `wskey`, `x-api-key`, …), so they never reach logs, errors, cursors, cache keys or sidecars.

## Errors

Every error has a stable code and a message written for the calling model. In the MCP server an error becomes a `ToolError` with that message; in the CLI it is printed to stderr. A failing source during search becomes an entry in `warnings` with the same code instead.

| Code | Retryable | When |
|---|---|---|
| `invalid_argument` | no | An argument fails validation (bad clip id, bad limit, …). |
| `invalid_cursor` | no | The cursor is malformed, tampered with, or belongs to a different query. |
| `unknown_source` | no | No source has this id. |
| `source_disabled` | no | The source exists but is disabled; the message gives the reason. |
| `missing_api_key` | no | The source needs an API key in an environment variable. |
| `api_key_rejected` | no | The source refused the configured API key (HTTP 401/403, or the source's own bad-key answer); check the key. |
| `clip_not_found` | no | The source has no clip with this id. |
| `rendition_not_found` | no | The rendition id is not offered for this clip. |
| `upstream_error` | yes | The source returned an error or an unexpected response. |
| `upstream_timeout` | yes | The source did not answer in time. |
| `rate_limited` | yes | The source is rate-limiting requests. |
| `deadline_exceeded` | yes | The source was still running at the search deadline. |
| `license_flag_missing` | no | The source's results lack the flag that marks an item as free, so all of them are hidden. Use other sources; check for a newer openfootage. |
| `deep_paging_limit` | no | The source cannot page deeper; refine the query. |
| `source_gave_up` | yes | The source failed twice in a row and was dropped from this result set. |
| `host_not_allowed` | no | A download URL or redirect left the source's allowed hosts. |
| `download_too_large` | no | The download exceeds the size limit. |
| `download_bad_content` | no | The content is not a video file. |
| `download_failed` | yes | The download failed (network, checksum mismatch, disk). |
| `provider_load_failed` | no | A third-party provider could not be loaded (reported by `list_sources`). |
| `internal` | no | An unexpected error; details are in the server log. |

## Settings and logging

Settings come from `OPENFOOTAGE_*` environment variables (see the [README](../README.md#configuration) and [.env.example](../.env.example)). API keys are `SecretStr` settings (`OPENFOOTAGE_<SOURCE>_API_KEY`), hidden in reprs and dumps. Logging uses the standard library and goes to stderr only, because stdout carries the MCP protocol. Secrets are redacted before anything is logged, put in a warning or error message, used as a cache key, or written to a sidecar.

## Extending

- New built-in source: [adding-a-provider.md](adding-a-provider.md).
- Why providers look the way they do: [ADR 0001](adr/0001-provider-protocol.md).
- Why the cursor works the way it does: [ADR 0002](adr/0002-pagination-cursor.md).
- How videos and still images share one protocol: [ADR 0003](adr/0003-media-types.md).
