# Art Institute of Chicago (`aic`)

Status: implemented (v0.3), still images only, keyless, enabled by default.

## Terms of use

- API documentation: <https://api.artic.edu/docs/>; open-access and API terms: <https://www.artic.edu/open-access/public-api>
  (the `terms_url`). Images of public-domain works are released under CC0; images of other works are limited to
  843 px and stay under copyright.
- AIC asks API users to identify themselves with an `AIC-User-Agent: <project> (<contact>)` header. The provider
  sends the shared openfootage User-Agent there (it carries `OPENFOOTAGE_CONTACT` only when the user sets it).

## Rate limits and politeness

- Anonymous: 60 requests per minute (live header `x-ratelimit-limit: 60`). One request at a time, 1 s apart.
- `limit` ≤ 100; **no more than 1,000 records per search** (`page × limit > 1000` answers HTTP 403
  `{"error": "Invalid number of results"}`, verified 2026-12-19). `max_offset` is 1,000; the provider never requests
  a page past it and reports `deep_paging_limit`; a 403 with that body is mapped the same way.

## Search mapping

- `GET https://api.artic.edu/api/v1/artworks/search?q=<query>&page=<n>&limit=<size>&fields=id,title,is_public_domain,image_id,artist_display,artist_title,date_display,copyright_notice,thumbnail,credit_line&query[term][is_public_domain]=true`
  (offset windows through at most two pages). The public-domain filter is always sent (`ServerFilter.LICENSE`):
  other images are 843 px and unknown-licence, so they would only be hidden.
- Clip: `clip_id` = `id`; `title`; `creator` = `artist_title`, else the first line of `artist_display`;
  `date` = `date_display`; `description` = `thumbnail.alt_text`; `width`/`height` = `thumbnail.width/height` (the
  full image size); `thumbnail_url` = IIIF 843 px; `page_url` = `https://www.artic.edu/artworks/<id>`.
- A record without a valid `image_id` (UUID) is a clip with `unusable_reason = "no image"`; a record with an unsafe
  id or the wrong shape is an unusable placeholder.
- A nonsense query still matched every public-domain work live (total 62,347), so there is no recorded empty page.

## License mapping

| Evidence | Result |
|---|---|
| `is_public_domain: true` and no `copyright_notice` | `CC0-1.0`, basis `cc0`, `explicit-per-item`; `credit_line` as `source_statement` |
| anything else (`false`, missing, or any copyright notice) | unknown; the notice is the `source_statement` |

Details re-check the flag. Goldens: `tests/fixtures/licenses/aic/`.

## Renditions

IIIF JPEGs on `www.artic.edu`: `https://www.artic.edu/iiif/2/<image_id>/full/<w>,/0/default.jpg` with ids `w843`,
`w1200`, `w1686` for public-domain works (`w843` only for others). Widths larger than the image are omitted (AIC does
not upscale; an image narrower than 843 px gets one rendition at its own width); heights are scaled from the full
size. `full/full` answers 403, so there is no `max`.

## Open items

- **Downloads need the `AIC-User-Agent` header.** Verified 2026-12-21: `www.artic.edu/iiif/…` answers HTTP 403
  (a Cloudflare challenge) to a request with only the openfootage User-Agent, and 200 when `AIC-User-Agent` is also
  sent. The core downloader (`HttpClient.stream_download`) sends no provider headers, so `download_clip` fails for
  this source until the core can carry a per-provider download header (for example a `DownloadTarget.headers` or
  `ProviderInfo` field). The live test fetches the rendition with the header itself.
