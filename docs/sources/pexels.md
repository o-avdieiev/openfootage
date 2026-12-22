# Pexels (`pexels`)

Status: implemented (videos v0.2, photos v0.3), **unverified against the live API**. Media types: `video`, `image`. Needs a free API key in
`OPENFOOTAGE_PEXELS_API_KEY`; without it the source is disabled (`missing API key: set OPENFOOTAGE_PEXELS_API_KEY`).

> **New Pexels API keys are currently paused.** As of 2026-12-19 the key request page says new API key issuance is
> paused and cannot be requested. The provider was therefore built from the official API documentation
> (<https://www.pexels.com/api/documentation/>, read 2026-12-19) with synthetic fixtures constructed from the
> documented response shapes. No request has been made to `api.pexels.com`. Items marked **[verify with key]** below
> must be checked, and the fixtures replaced by recorded responses, once a key exists.

## Getting a key

Create a free account at <https://www.pexels.com/join/>, then request a key at <https://www.pexels.com/api/new/>
(paused at the time of writing). Set it in the MCP client's `env` block; never commit it.

## Terms of use

From the API documentation's guidelines (<https://www.pexels.com/api/documentation/#guidelines>, the `terms_url`):

- Show a prominent link to Pexels wherever API results are displayed (for example "Videos provided by Pexels").
  Every openfootage hit carries `page_url` on `www.pexels.com`.
- Credit the videographer when possible ("Video by <name> on Pexels"). Hits carry `creator` (`user.name`) and the
  courtesy `attribution_text`.
- Do not copy or replicate Pexels' core functionality.
- Do not abuse the API or try to work around its rate limits; access can be terminated.

Media are under the Pexels License (<https://www.pexels.com/license/>).

## Rate limits and politeness

- Documented default: 200 requests per hour and 20,000 per month. `X-Ratelimit-Limit`, `X-Ratelimit-Remaining` and
  `X-Ratelimit-Reset` arrive on 2xx responses only; HTTP 429 means the limit is exceeded and maps to `rate_limited`.
- openfootage sends one request at a time, at least 1 s apart. A search window uses at most two native pages.
- The key travels in the `Authorization` header (raw key, no `Bearer`); headers are never logged or part of the cache
  key. HTTP 401 or 403 maps to `api_key_rejected` **[verify with key: the documentation shows no error bodies]**.

## Search mapping

- `GET https://api.pexels.com/v1/videos/search?query=<query>&page=<n>&per_page=<size>` (page size ≤ 80). The
  documentation marks the older `/videos/...` path as deprecated, so only `/v1/videos/...` is used
  **[verify with key]**.
- `min_height` is passed on as the `size` minimum: ≥ 2160 → `large` (4K), ≥ 1080 → `medium` (Full HD), ≥ 720 →
  `small` (HD); lower values send no `size`. The service still checks the height of every hit. How Pexels applies
  `size` to portrait videos is not documented **[verify with key]**.
- No deep-paging cap is documented (`max_offset` unset) **[verify with key: e.g. page 200 of a broad query]**.
- A page is exhausted when it has no `next_page` or fewer videos than `per_page`. `total` = `total_results`.
- A body without a `videos` list is treated as an error, retried and never cached.
- Clip: `clip_id` = `id` (digits only); `title` from the `url` slug (`/video/<slug>-<id>/` → "Slug words"; Pexels has
  no title field), else `Pexels video <id>`; `page_url` = `url` when it is on `https://www.pexels.com/`, else
  `https://www.pexels.com/video/<id>/`; `duration_s` = `duration`; `width`/`height`; `thumbnail_url` = `image`, else
  the first `video_pictures[].picture` (HTTPS only); `creator` = `user.name`. No description or date.
- A record without a positive numeric id becomes an unusable placeholder clip (never dropped).

## Photo search mapping (v0.3)

Built from the documentation ("Search for Photos", "Get a Photo", the Photo resource) with synthetic fixtures
(`search_photos.json`, `photo.json`); same key, header, politeness bucket, paging and exhaustion rules as videos.

- `GET https://api.pexels.com/v1/search?query=<query>&page=<n>&per_page=<size>[&orientation=…][&size=…]`
  (page size ≤ 80). A body without a `photos` list is an error.
- `orientation` is sent as is (`landscape`, `portrait`, `square` are Pexels' own values). `min_width` is a hint for
  the `size` minimum (megapixels): ≥ 6000 → `large` (24 MP), ≥ 4000 → `medium` (12 MP), ≥ 2400 → `small` (4 MP);
  the service still checks every hit's width. Video searches send neither.
- Clip: `clip_id` = `photo-<id>` (video ids stay bare digits; the prefix tells `details` which endpoint to ask);
  `media_type` `image`; `duration_s` null; `title` = `alt`, else the `url` slug (`/photo/<slug>-<id>/`), else
  `Pexels photo <id>`; `page_url` = `url` on `https://www.pexels.com/`, else `https://www.pexels.com/photo/<id>/`;
  `width`/`height` = the original's; `thumbnail_url` = `src.medium`; `creator` = `photographer`. No date.
- A photo without a usable rendition is a clip with `unusable_reason` "no downloadable rendition".

## Photo details and renditions (v0.3)

- `GET https://api.pexels.com/v1/photos/<id>`. HTTP 404 → `clip_not_found`; 401/403 → `api_key_rejected`.
- Renditions from `src`: `original` (the upload, the photo's width/height), `large2x` (fits 1880×1300), `large`
  (fits 940×650), `medium` (350 px tall). Frames of resized renditions are computed from the documented imgix
  parameters, never upscaled **[verify with key: imgix `fit` default]**. `small`, `portrait`, `landscape` and `tiny`
  (crops or thumbnails) are not offered.
- Container from each URL's extension (`.jpeg`/`.jpg` → `jpg`, `.png` → `png`); other formats, non-HTTPS URLs and any
  host other than exactly `images.pexels.com` are skipped **[verify with key: host]**. No byte sizes.
- Licence exactly as for videos (Pexels License, same caveats and statement); credit form "Photo by <name> on
  Pexels" is covered by `creator` and the courtesy `attribution_text`. Goldens `photo_plain`, `photo_no_alt`
  (synthetic).

## Details and renditions

- `GET https://api.pexels.com/v1/videos/videos/<id>` (the documented path repeats `videos`). HTTP 404 →
  `clip_not_found`.
- Renditions come from `video_files[]`: id = `str(file.id)`, else `<quality>-<W>x<H>`, else `file-<index>`;
  container from `file_type` (`video/mp4` → `mp4`, `video/quicktime` → `mov`, `video/webm` → `webm`); width and
  height; no byte size. Files without a link, with a non-HTTPS link, or on a host other than `videos.pexels.com` are
  skipped **[verify with key: older items may link `player.vimeo.com/external/...`; add exact hosts only if seen
  in recorded responses]**.
- `best` = largest frame, `smallest` = smallest frame (no byte sizes are known).

## License mapping

- Every clip: id `LicenseRef-openfootage-pexels-license`, basis `platform-license`, confidence `source-default`,
  commercial use and derivatives allowed, attribution not required, no share-alike.
- Caveats on every clip: `publicity_likeness`, `trademark_insignia`, `no_endorsement`.
- `source_statement`: "Pexels License: free to use; no sale of unaltered copies, no use of identifiable people in a
  bad light, no implied endorsement."
- `attribution_text` (courtesy form): `"<title>" — courtesy <user>, via Pexels (Pexels License). Source: <page>`;
  without a user, `"<title>" — courtesy Pexels (Pexels License). Source: <page>`.
- The API carries no per-item rights field, so there is no per-item evidence to weigh. Goldens:
  `tests/fixtures/licenses/pexels/` (`plain`, `no_user`; synthetic).

## Open verification items

All **[verify with key]** items above: API path, error status codes and bodies for a bad key, the deep-paging
behaviour, `size` on portrait videos, the download hosts, and for photos the `/v1/search` and `/v1/photos/<id>`
paths, the `images.pexels.com` host and the computed rendition frames. Fixtures in `tests/fixtures/pexels/` are synthetic
until then; `tests/live/test_live_pexels.py` skips without a key.
