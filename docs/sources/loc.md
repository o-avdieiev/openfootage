# Library of Congress (`loc`)

Status: implemented, **off by default**. Enable it with `OPENFOOTAGE_ENABLED_SOURCES`, for example
`OPENFOOTAGE_ENABLED_SOURCES=nasa,commons,internet_archive,loc`.

Why off by default: loc.gov search results carry no rights field, so every LoC search hit has an unknown license
and is hidden unless the caller sets `commercial_only=false` or `include_unknown=true`. The rights text only
arrives with `get_clip_details`, and fetching it for every hit would cost one request per result against a
20-requests-per-minute limit. The JSON API is also slow (1–6 s per search, up to 20 s for an item after a 503).

## Terms of use

- Legal notices and the rights statement policy: <https://www.loc.gov/legal/>.
- The Library does not grant licenses; each collection or item carries a rights statement, and rights assessment is
  the user's responsibility. openfootage only reports what the item record says.
- Credit: items include a "Credit Line" in their rights text; openfootage uses it as the author in `attribution_text`.

## Rate limits and politeness

From "Working Within Limits" (<https://www.loc.gov/apis/json-and-yaml/working-within-limits/>, read 2026-12-19):

| Endpoint | Requests per minute | Blocked for, when exceeded |
|---|---|---|
| JSON/YAML API for loc.gov (search, item) | 20 | 1 hour |
| Media content on `/storage-services/` (`tile.loc.gov`) | 150 | 1 hour |
| Streaming services | 60 | 1 hour |

The page also says limits may drop under heavy load (429s or HTML CAPTCHA pages even below the listed rates),
paging past the 100,000th item is not supported, and up to 1,000 items per page are acceptable.

Provider settings: `max_concurrency=1`, `min_interval_s=3.0` (20 per minute), `timeout_s=10`, `max_page_size=100`,
`max_offset=100_000`. A CAPTCHA HTML page fails JSON parsing and becomes an `upstream_error` warning; a 429 is retried
by the shared HTTP client and then reported as `rate_limited`.

## Search mapping

- `GET https://www.loc.gov/film-and-videos/?q=<query>&fo=json&c=<size>&sp=<page>&at=results,pagination`, through
  `fetch_page_window` (page-based, at most two requests per window).
- `native_count = len(results)`; the page is exhausted when `pagination.next` is null; `total = pagination.of`.
- `clip_id` = `<id>` from the result `id` URL `http://www.loc.gov/item/<id>/` (ids look like `00694211`,
  `2021689967`, `afc2001001.105051`, `video-12402`). Results that are not items (no `/item/` URL) become unusable
  placeholder clips, so positions match native positions.
- Results whose `online_format` lacks `video` (for example audio-only oral histories) are kept as clips with
  `unusable_reason="not a video (<formats>)"`; the service hides them as `filtered`.
- `title`; `date`; `creator = contributor[0]` (lower-cased by the search index); `description = description[0]`
  (HTML stripped, 500 chars); `thumbnail_url = image_url[0]` only when on `tile.loc.gov` (protocol-relative URLs are
  upgraded to HTTPS); `page_url = https://www.loc.gov/item/<id>/`.
- `duration_s` from `resources[0].duration` when the result has exactly one resource (present for some collections,
  e.g. the Paper Print films and Veterans History Project); `width`/`height` are not set (the resource size often
  describes the poster image, not the video).
- License: always unknown in search (`LicenseRef-openfootage-unknown`, confidence `unknown`).

## License mapping (details)

`GET https://www.loc.gov/item/<id>/?fo=json&at=item,resources`; `item.rights` is HTML free text.

| Rights text (`item.rights` or `item.rights_advisory`) | License |
|---|---|
| `item.rights_advisory`, or the first `item.rights` paragraph, **starts with** "No known restrictions on publication" (collection prose that merely mentions the phrase does not count) | `LicenseRef-openfootage-no-known-restrictions`, basis `rightsstatements`, confidence `inferred`, commercial use and derivatives `true`, attribution unknown, US jurisdiction note |
| anything else | unknown, with the stripped text (300 chars) as `source_statement` |

Observed statements (2026-12-19):

- Paper Print films (e.g. `00694211`): a collection-wide statement that the Library "is not aware of any U.S.
  copyright or other restrictions in the vast majority of motion pictures in these collections", plus caveats.
  This is not an item-level determination, so it stays **unknown** in v0.1; the text is kept in
  `source_statement` for the user to judge. Treating it as `pd-unspecified` at `inferred` is a v0.1.1 candidate.
- Event webcasts (e.g. `2021689967`): "include copyrighted materials that the Library has permission from
  rightsholders to present" → unknown, and the resource is `download_restricted`.
- No film item with the exact "No known restrictions on publication" phrase was found in a handful of requests; that
  phrase is common on Prints & Photographs records. The golden for it uses a synthetic fixture (see the fixture README).

## Details and renditions

- Renditions come from `resources[].files`, a list of lists of file records. Entries with a `video/*` `mimetype` and
  an HTTPS `url` on `tile.loc.gov` become renditions: `id` = file name (`00047124.mp4`, `00047124.mov`; a `-2`
  suffix keeps ids unique), `container` from the MIME type (`mp4`, `mov`, `webm`, `mpg`), `bytes = size`,
  `width`/`height` when given (usually null for video files).
- The first record of a group is often a player configuration (`mimetype: application/x-video`) and is ignored, as are
  images, captions and HLS streams (`video_stream`, `.m3u8`).
- `download_restricted: true` on a resource → no renditions from it; `resolve_download` then raises
  `rendition_not_found` naming the item as view-only. (The files are technically reachable; the flag is honoured.)
- `best` = largest frame, then most bytes (the `.mov` master for Paper Print films); `smallest` = fewest bytes.
- 404 → `clip_not_found`. loc.gov answers transient failures with HTTP 503 and a JSON body
  `{"status": 503, "exception": "service unavailable"}`; such bodies are rejected (never cached) even if served with 200.

## Verification status (2026-12-19)

| Item | Result |
|---|---|
| Rate limits | Verified from the documentation page above: 20/min for the JSON API, 150/min for storage. |
| Max page size | `perpage_options` in responses are 25/50/100/150; docs allow up to 1,000. Kept at 100. |
| Deep paging | Documented as 100,000 items; not exercised (`max_offset=100_000`). |
| Media hosts | Files, thumbnails and posters are on `tile.loc.gov` (`/storage-services/`); a range request returns 206 `video/mp4` without redirects. `cdn.loc.gov` was not seen and is **not** allowlisted. |
| File layout | Verified on two items (see fixtures): `resources[].files` is `list[list[record]]` on the item endpoint and an integer count in search results. |
| Rights field | Search: none. Item: `rights` (HTML list), `rights_advisory` (null on the sampled film items). |
| Latency | Search 1.3–5.2 s; item 4 s, one item returned 503 then took 20 s. The 10 s timeout may cut slow item calls. |
