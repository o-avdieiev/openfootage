# ADR 0002: Pagination cursor

Status: accepted (v0.1)

## Context

One search page merges results from several sources. Each source has its own paging (offset or page number), its own deep-paging cap, and can fail, time out or drop records it cannot parse. Results are filtered (license, metadata), deduped and ranked before `limit` hits are returned, so the number of items consumed from each source differs from the number shown. The server is stateless between calls, and the client is a language model that will pass the cursor back verbatim.

Requirements: no duplicates and no gaps across pages for deterministic sources; every walk terminates, even with a source that stays down; a cursor cannot be reused with a different query; tampered cursors are rejected.

## Decision

The cursor is unpadded `base64url(JSON)` of a validated model:

```json
{"v": 1, "qh": "<16 hex chars>",
 "p": {"nasa": {"off": 20, "done": false, "fails": 0, "native": null},
       "commons": {"off": 13, "done": false, "fails": 1, "native": null}}}
```

- **`qh`** is a SHA-256 prefix of the normalised query, the resolved source list and every filter and license parameter, but not `limit` or `cursor`. A cursor from a different query gives `invalid_cursor`.
- **`off`** is the number of that source's native results **consumed**, in its native order. `native` holds an opaque continuation token for token-paged APIs (none in v0.1).
- **One page:** each source that is not `done` is asked for `size = min(max_page_size, limit)` results starting at `off` (capped at `max_offset`). The service classifies, dedupes and ranks, then emits the top `limit`.
- **Advancing:** when a source returned a clip for every native result in its window, `off` grows by the longest prefix of the window made only of emitted, hidden or duplicate items. Hidden items are consumed and counted once; a fully hidden window still advances; outranked visible items are fetched again next time. Reciprocal-rank fusion keeps each source's emitted items a prefix of its visible items, so nothing is skipped. When a source dropped records (`len(clips) < native_count`), the whole window is consumed.
- **Done:** a source is done when it marks the page `exhausted`, when the window was short, or when it reaches `max_offset` (with a `deep_paging_limit` warning). A non-exhausted page with `native_count == 0` is treated as exhausted with an `upstream_error` warning, so the state always changes.
- **Failures:** a source that fails or times out keeps its `off` and increments `fails`; a success resets it. After **two consecutive failures** the source is marked done with a `source_gave_up` warning. A decoded cursor with `fails ≥ 2` is treated as done.
- **`next_cursor` is `null`** when every source is done. A page can hold fewer than `limit` hits; callers continue while `next_cursor` is not null.
- **Validation:** an unknown `v`, a different `qh`, a source set that differs from the resolved sources, a decoded size over 2 KB, an `off` beyond the source's `max_offset`, or any model validation failure gives `invalid_cursor`.

## Consequences

- The server keeps no session state; any process can serve the next page.
- Ranking is per page (fused within each window), not a global order across pages. Dedupe across pages is best-effort.
- Outranked items are re-fetched; the native-request cache absorbs most of that cost.
- The cursor is not signed. It is validated and bound to the query, and the worst a forged cursor can do is skip or repeat results for the caller who forged it.

## Alternatives considered

- **Page numbers per source.** Rejected: a page number cannot express "consumed 13 of 20", so filtered or outranked items would be lost or repeated.
- **Server-side sessions.** Rejected: stdio servers restart often, and state would leak memory across long sessions.
- **Fetching everything up front and paging locally.** Rejected: many native requests per query, and deep-paging caps make it impossible for large result sets.
- **Signing the cursor (HMAC).** Deferred: it needs a persistent secret and protects nothing that validation does not already cover for a local, single-user server.
