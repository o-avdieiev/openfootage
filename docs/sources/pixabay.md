# Pixabay (`pixabay`)

Status: implemented (videos v0.2, images v0.3). Media types: `video`, `image`. Enabled by default when `OPENFOOTAGE_PIXABAY_API_KEY` is set; without it the source is
disabled with `missing API key: set OPENFOOTAGE_PIXABAY_API_KEY`.

## Getting a key

Create a free account at <https://pixabay.com/accounts/register/>; while logged in, the key is shown in the
`key` parameter section of <https://pixabay.com/api/docs/>. Set it in the MCP client's `env` block; never commit it.

## Terms of use

- API documentation and terms: <https://pixabay.com/api/docs/>; site terms: <https://pixabay.com/service/terms/>
  (the `terms_url`).
- Show users where the results come from: every hit carries `page_url` (the Pixabay page) and `creator` (the
  uploader), and the attribution line names Pixabay.
- No permanent hotlinking of images: Pixabay asks API users to download images to their own storage. openfootage
  always downloads (it never hands out an image URL to embed), and the image URLs it uses are temporary anyway.
- Real human requests only, no systematic mass downloads. openfootage searches on a user's request and downloads
  one user-requested clip at a time; it never prefetches media.
- Responses must be cached for 24 hours: every request is made with `cache_ttl_s=86400` (the server also sends
  `Cache-Control: max-age=86400`). Setting `OPENFOOTAGE_CACHE_TTL_S=0` still disables caching altogether.

## Rate limits and politeness

- 100 requests per 60 seconds per key (verified live: `X-RateLimit-Limit: 100`, `X-RateLimit-Reset: 60`).
  The provider sends one request at a time, at least 0.7 s apart. HTTP 429 → `rate_limited`.
- Only the first 500 hits of a query are reachable (`totalHits` is capped at 500 while `total` can be far larger).
  Verified live on 2026-12-19: a page whose first position is at most 500 answers 200 (`page=11&per_page=50`,
  `page=3&per_page=200`, which even returns positions 500-599); a later page answers HTTP 400
  `[ERROR 400] "page" is out of valid range.` `max_offset` is 500. The provider never requests a page that starts
  at or past 500, drops hits past position 500, and reports `deep_paging_limit` when a window reaches the cap.

## Search mapping

- `GET https://pixabay.com/api/videos/?key=<key>&q=<query>&page=<n>&per_page=<size>&safesearch=true[&min_height=<h>]`
  (page size 3–200), served as an offset window through at most two native pages.
- `q` longer than 100 characters answers HTTP 400; the provider collapses whitespace and cuts the query at the last
  word boundary within 100 characters (or hard at 100 for a single long word).
- `per_page` below 3 answers HTTP 400 (verified live). Windows of 1 or 2 clips request 3 and return only the
  requested clips (`native_count` = the clips returned; not exhausted, since more records exist upstream).
- `min_height` is sent when the search asks for one. Pixabay applies it to the original upload, which can be taller
  than the largest downloadable rendition (`min_height=2160` returned a clip whose renditions stop at 1080p), so
  the service's own height filter still decides.
- A page is exhausted when it is short, reaches `totalHits`, or reaches the 500-hit cap. `total` = `totalHits`.
- A body without a `hits` list is treated as an error, retried and never cached.
- Clip: `clip_id` = `id` (digits), `title` = `heading` without its trailing "Video" (the API returns headings such
  as "Golden waves washing ashore Video"), else the first three `tags` title-cased, else `Pixabay video <id>`;
  `description` = `description`; `duration_s` = `duration`; `width`/`height` from the largest non-empty rendition;
  `thumbnail_url` = `videos.medium.thumbnail`; `page_url` = `pageURL`; `creator` = `user`; `date` = the upload date
  in the CDN path (`/video/YYYY/MM/DD/`).
- A record without an id, with a non-numeric id or of the wrong shape becomes an unusable placeholder clip; a record
  without any downloadable rendition becomes a clip with `unusable_reason`.

## Image search mapping (v0.3)

- `GET https://pixabay.com/api/?key=<key>&q=<query>&page=<n>&per_page=<size>&safesearch=true[&min_width=<w>][&min_height=<h>][&orientation=horizontal|vertical]`
  (verified live 2026-12-19). Same key, paging (3–200 per page, 500-hit cap, `deep_paging_limit`), query truncation,
  24-hour cache and politeness bucket as videos. `image_type` is left at its default `all` (photos, illustrations,
  vectors; vectors are served as PNG/JPEG renders).
- `orientation`: `landscape` → `horizontal`, `portrait` → `vertical`; `square` has no upstream filter and is left to
  the service. `min_width`/`min_height` apply to the original upload, which is larger than any rendition the API
  serves, so the service's own filters (on the clip's served size) still decide.
- Clip: `clip_id` = `image-<id>` (video ids stay bare digits; the prefix tells `details` which API to ask);
  `media_type` `image`; `duration_s` null; `title` = `heading` without its trailing type word (`… photo`,
  `…, illustration`, `… Vector`), else the first three tags, else `Pixabay image <id>`; `width`/`height` = the
  `large` rendition's frame (the largest file reachable, not the original `imageWidth`×`imageHeight`);
  `thumbnail_url` = `previewURL` (150 px, `cdn.pixabay.com`); `page_url` = `pageURL` (`/photos/…`, `/illustrations/…`,
  `/vectors/…`); `creator` = `user`; `date` = the upload date in the preview path (`/photo/YYYY/MM/DD/`).
- An image whose `largeImageURL` and `webformatURL` are both missing, non-HTTPS, off Pixabay's hosts or not
  `.jpg`/`.png` is a clip with `unusable_reason` "no downloadable rendition".

## Errors

Errors are an HTTP status with a plain-text body (verified live):

| Status | Body | Mapping |
|---|---|---|
| 400 | `[ERROR 400] Invalid or missing API key (https://pixabay.com/api/docs/).` | `api_key_rejected` |
| 400 | `[ERROR 400] "per_page" is out of valid range.` / `Search query "q" may not exceed 100 characters.` / `"page" is out of valid range.` | never sent: the provider keeps all three in range |
| 404 | `[ERROR 404] Video #<id> does not exist.` (video details) | `clip_not_found` |
| 400 | `[ERROR 400] Image #<id> does not exist.` (image details, verified live) | `clip_not_found` |
| 429 | — | `rate_limited` |

The HTTP client does not keep text bodies, so every 400 (and any 401/403) is reported as `api_key_rejected`; the
other 400 causes are prevented before the request. The exception is an image id lookup: its 400 means an unknown
image, so it is `clip_not_found` (only 401/403 there are `api_key_rejected`; a bad key already fails the search that
produced the id).

## License mapping

- Every upload is under the Pixabay Content License: id `LicenseRef-openfootage-pixabay-content-license`, basis
  `platform-license`, confidence `source-default`; commercial use and derivatives allowed, no attribution required,
  no share-alike.
- Caveats on every clip: `publicity_likeness`, `trademark_insignia`, `no_endorsement`.
- Images use exactly the same licence, caveats and attribution as videos (one licence for every upload).
- `source_statement`: "Pixabay Content License: free commercial use; no standalone redistribution or sale, no
  trademark use on goods, no deceptive or offensive use of depicted people."
- `isAiGenerated: true` (present on video and image records, verified live) adds the `ai_generated` caveat (v0.3) and
  "Pixabay marks this video|image as AI-generated." to the statement. The caveat is a disclosure, not a rights limit:
  it never downgrades the licence, and the service hides such items unless `exclude_ai_generated` is false.
- Attribution (courtesy form, not required): `"<title>" — courtesy <user>, via Pixabay (Pixabay Content License).
  Source: <page URL>`; without a user, `courtesy Pixabay`.

## Details and renditions

- `GET https://pixabay.com/api/videos/?key=<key>&id=<id>`; the record with that very id is used, otherwise (or on
  HTTP 404) `clip_not_found`.
- Renditions `large`, `medium`, `small`, `tiny` in that order, container `mp4`, with width, height and `bytes` =
  `size`. Entries with an empty `url` or `size` 0 (`large` is often empty), non-HTTPS URLs or a host other than
  `cdn.pixabay.com` are skipped. `best`/`smallest` use `pick_rendition`.
- Download host: `cdn.pixabay.com` (verified live: every rendition and thumbnail URL in a 200-hit page).

## Image details and renditions (v0.3)

- `GET https://pixabay.com/api/?key=<key>&id=<id>` for an `image-<id>` clip id.
- Renditions, both `pixabay.com/get/…` URLs (temporary: "URL valid for 24 hours" in the API docs):
  - `large` = `largeImageURL`, at most 1280 px on the long side; width/height computed from
    `imageWidth`×`imageHeight` scaled to 1280 (never upscaled). Verified live: 3500×2246 → a 1280×821 JPEG.
  - `web` = `webformatURL` (640 px), width/height = `webformatWidth`×`webformatHeight`.
  - Container from the URL's extension (`jpg`; `png` for many illustrations and vectors); `bytes` unknown
    (`imageSize` is the original's size).
  - `fullHDURL`, `imageURL` (original) and `vectorURL` need approved full API access and are not used.
- Download hosts: `cdn.pixabay.com` and `pixabay.com` (exact hosts in `/get/` URLs; verified by a live download).
- The 24-hour response cache and the 24-hour URL lifetime coincide: a details response served from cache near the
  end of its day can carry an expired URL, which fails the download (`download_failed`); asking again after the cache
  entry expires fetches a fresh URL.

## Verification items

| Item | Status |
|---|---|
| Endpoint, `key` query parameter, details by `id` | verified live 2026-12-19. |
| Download host `cdn.pixabay.com` | verified (1,772 media URLs in one page, all on `cdn.pixabay.com`). |
| `totalHits` cap 500 and out-of-range pages | verified; see Rate limits. |
| `per_page` minimum 3, `q` maximum 100 characters | verified (HTTP 400 text bodies above). |
| Bad key | verified: HTTP 400 `text/plain` `[ERROR 400] Invalid or missing API key …`. |
| `heading`, `description`, `isAiGenerated` fields | seen live; not in the API documentation at the time. |
| Image search, filters, `isAiGenerated` on images and videos | verified live 2026-12-19 (`q=lighthouse`). |
| Image details; unknown image id → HTTP 400 | verified live 2026-12-19. |
| `/get/` image download, content checks, `large` frame size | verified live 2026-12-19 (`make live`). |
