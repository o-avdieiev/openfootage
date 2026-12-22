# Smithsonian Open Access (`smithsonian`)

Status: implemented (v0.3), images only, CC0 items only. Needs a free api.data.gov key in
`OPENFOOTAGE_SMITHSONIAN_API_KEY`; without it the source is disabled
(`missing API key: set OPENFOOTAGE_SMITHSONIAN_API_KEY`). The public `DEMO_KEY` is never used as a default.

Recorded on 2026-12-19 with `DEMO_KEY` (two requests: one search, one content call). Items marked
**[verify with key]** need a real key.

## Getting a key

Sign up at <https://api.data.gov/signup/> (the key arrives by email at once). Set it in the MCP client's `env` block;
never commit it.

## Terms of use

Smithsonian Terms of Use (<https://www.si.edu/termsofuse>, the `terms_url`) and the Open Access policy
(<https://www.si.edu/openaccess>): items marked CC0 may be used for any purpose without permission; other items carry
"usage conditions". Both pages answered HTTP 403 to a scripted request on 2026-12-19 (bot protection), so their
current text was not re-read **[verify]**. The Smithsonian asks for, but does not require, a credit line; hits carry a
courtesy `attribution_text` and the object's credit line as `source_statement`.

## Rate limits and politeness

- api.data.gov: 1,000 requests per hour per key (`X-Ratelimit-Limit`/`X-Ratelimit-Remaining` headers; `DEMO_KEY`
  showed a limit of 10). HTTP 429 → `rate_limited`.
- One request at a time, at least 0.5 s apart; one request per search window.
- The key travels as the `api_key` query parameter, which is always redacted in logs and never part of a cache key.
  HTTP 401/403 (api.data.gov's `API_KEY_INVALID`/`API_KEY_MISSING`) → `api_key_rejected` **[verify with key: exact
  status of an invalid key]**.

## Search mapping

- `GET https://api.si.edu/openaccess/api/v1.0/search?q=(<words>) AND online_media_type:Images AND media_usage:CC0&start=<offset>&rows=<size>&api_key=…`
  (rows ≤ 100). `media_usage:CC0` is always applied upstream (`ServerFilter.LICENSE`); verified on 2026-12-19
  (2,334 CC0 image records for "locomotive"). Solr syntax characters in the caller's words become spaces, so a query
  cannot change the filter or break the request.
- Deep paging: no documented cap; a 10,000-row Solr window is assumed (`max_offset`). The provider never requests past
  it and reports `deep_paging_limit` **[verify with key]**.
- Exhausted when the page is short or `start + rows ≥ rowCount`; `total` = `rowCount`.
- Clip: one per record. `clip_id` = row `id` (`ld1-…-0`, Windows-safe); `title` = `title` (HTML such as `<I>`
  stripped), else `Smithsonian object <id>`; `creator` = first `freetext.name`; `date` = first `freetext.date`;
  `width`/`height` and `thumbnail_url` from the chosen image (below); `page_url` = `record_link` when HTTPS, else
  `https://collections.si.edu/search/detail/<url>` for an `edanmdm:` record (**synthetic URL pattern [verify]**),
  else the Open Access home page. `duration_s` is null.
- The chosen image is the record's first `online_media.media[]` of type `Images` whose `usage.access` is `CC0`, else
  its first image. Records without any image → unusable placeholder; unparseable records or unsafe ids → unusable.

## Details and renditions

- `GET https://api.si.edu/openaccess/api/v1.0/content/<id>?api_key=…` (the answer's `response` is the row). HTTP
  404, another id or a record without images → `clip_not_found`.
- Renditions from the chosen image's `resources[]` on `ids.si.edu` (HTTPS only): "High-resolution JPEG" → `jpg`,
  "High-resolution TIFF" → `tif` (explicit only; `best` and `smallest` choose JPEGs), "Screen Image" → `screen`
  (assumed JPEG, size unknown **[verify]**). Thumbnails are not offered as renditions. Other images of the record are
  reachable through its page only.

## License mapping

- `CC0-1.0`, basis `cc0`, confidence `explicit-per-item` only when **all** hold: the record's
  `metadata_usage.access` is `CC0`; the chosen image's `usage.access` is `CC0`; every `freetext.objectRights` entry
  says CC0; and no `objectRights`, `notes` or `creditLine` text carries a copyright notice (`©`, "(c) 1960",
  "copyright", not negated). Anything else → **unknown**, with the rights statements and credit line kept in
  `source_statement` (restrictive evidence wins; the stricter of record and image rights applies).
- `attribution_text`: `"<title>" — courtesy <museum>, via Smithsonian Open Access (CC0 1.0). Source: <page>` (museum
  = `data_source`). `source_statement` = `Credit line: <creditLine>`.
- No caveats by default. Goldens: `tests/fixtures/licenses/smithsonian/` (`nmah_cc0`, `cooper_hewitt_cc0` recorded;
  `usage_conditions` synthetic).

## Open verification items

Invalid-key status, the deep-paging window, the `collections.si.edu` page URL pattern, the "Screen Image" format, and
the terms pages' current text. `tests/live/test_live_smithsonian.py` skips without a key.
