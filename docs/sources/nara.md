# US National Archives Catalog (`nara`)

Status: implemented (v0.2) from the official API documentation; **not yet verified against the live API with a key**
(see [Open verification items](#open-verification-items)). Enabled by default once `OPENFOOTAGE_NARA_API_KEY` is set;
without it the source is disabled with `missing API key: set OPENFOOTAGE_NARA_API_KEY`.

> This product uses the National Archives Catalog API but is not endorsed or certified by the National Archives and
> Records Administration.

NARA's API terms require that notice in every application that uses the API; it is also part of the source's
`license_summary` shown by `list_sources`.

## Getting a key

- Email `Catalog_API@nara.gov` and ask for a read-only Catalog API v2 key (free). Keys are issued by hand and can take
  several days.
- Set it in the MCP client's `env` block as `OPENFOOTAGE_NARA_API_KEY` (never commit it). openfootage sends it in the
  `x-api-key` header; it is never logged, never part of a cache key and never shown in errors.
- NARA deactivates keys unused for 12 months; email the same address to check or replace a key.

## Terms of use

- API terms: <https://www.archives.gov/research/catalog/help/api> (the `terms_url`; read 2026-12-19).
- **No caching or storing.** The terms ask users not to cache or store content returned by the API, so every NARA
  request is sent with `cache_ttl_s=0`: nothing from NARA enters openfootage's response cache, even when caching is on.
  Downloaded media files and their sidecars are the user's own copies of the records, not API content.
- **No scraping or bulk download** through the API. For bulk data NARA points to its dataset on the AWS Open Data
  registry. openfootage only runs the searches a user asks for.
- The not-endorsed notice above must be shown; NARA's name may identify the source, its logos may not be used.

## Rate limits and politeness

- **10,000 queries per month per key.** Exceeding it blocks the key until the first of the following month. Every
  search window costs one or two queries and every `get_clip_details` / `download_clip` call one query (no caching,
  see above). The provider sends one request at a time, at least 1 s apart.
- HTTP 429, or a 403 whose message mentions a limit or quota, maps to `rate_limited`; other 401/403 answers map to
  `api_key_rejected`.
- Without a key, or with a wrong one, `catalog.archives.gov` answers the API path with its HTML web page and HTTP 200
  (seen 2026-12-19 through CloudFront, `x-cache: Error from cloudfront`). The provider reports that as
  `upstream_error` naming `OPENFOOTAGE_NARA_API_KEY` (it cannot tell a bad key from an outage that serves the same
  page), and never caches it.

## Search mapping

- `GET https://catalog.archives.gov/api/v2/records/search?q=<query>&typeOfMaterials=Moving Images&availableOnline=true&page=<n>&limit=<size>`
  (page size ≤ 100; the API allows 1,000), served as an offset window through at most two native pages.
- Deep paging: `page`/`limit` paging stops at 10,000 results (`searchAfter` is not used). `max_offset` is 10,000; the
  provider never requests past it and reports `deep_paging_limit`.
- A body without `body.hits.hits[]` is treated as an error, retried, then `upstream_error`.
- A page is exhausted when it has fewer hits than `limit` or reaches `body.hits.total.value` (`total`).
- Clip (from `hits[]._source.record`): `clip_id` = `naId` (digits only), `title` (falls back to `NAID <n>`),
  `description` = `scopeAndContentNote` (HTML stripped, ≤ 500 characters), `creator` = the first `creators[].heading`
  of type `Most Recent`, else any heading, else `National Archives`; `date` = the first `productionDates[]` at the
  precision NARA records (`1945`, `1945-06` or `1945-06-12`; `logicalDate` is not used because it pads unknown months
  and days); `thumbnail_url` = the video object's `thumbnailUrl` on an allowlisted host;
  `page_url` = `https://catalog.archives.gov/id/<naId>`.
- The record carries no duration or frame size, so `duration_s` and `height` are unknown and duration/height filters
  cannot be verified for NARA hits.
- Records whose `naId` is missing or not a positive integer, or which are not a `{_source: {record}}` hit, become
  unusable placeholders (never dropped). A record with no video digital object (`.mp4`, `.mov`, `.m4v` by filename or
  URL) is a clip with `unusable_reason` `no online video file`; one whose videos are all on other hosts gets
  `video file is not on an allowlisted host`.

## License mapping

NARA "will not confirm copyright or public domain status", and its catalog holds donated films (newsreels, home movies,
company films) next to federal works, so the mapping only trusts the per-record `useRestriction`, and restrictive
evidence always wins:

| `useRestriction` | Result |
|---|---|
| `status` = `Unrestricted` (any case), no `specificUseRestrictions`, no copyright notice (`©`, `(c) <year>`, "copyright") in `note` or the title | `LicenseRef-openfootage-no-known-restrictions`, basis `agency-policy`, confidence `inferred`, caveats `no_endorsement` and `music_rights` (newsreels often carry licensed music), jurisdiction note saying NARA does not confirm copyright status |
| `Restricted - Partly`, `Restricted - Fully`, `Restricted - Possibly`, an empty or other status | unknown |
| `Unrestricted` with any `specificUseRestrictions` entry (`Copyright`, `Donor Restrictions`, …) | unknown |
| `Unrestricted` with a copyright notice in `note` or the title | unknown |
| no `useRestriction` | unknown |

- NARA records are never mapped to `us-gov-pd`, even for federal creators: the use status is the only rights field,
  and the creator does not prove the footage has no third-party material.
- `source_statement` = status, note and specific restrictions joined with ` | ` (at most 300 characters).
- Credit: `"<title>" — courtesy National Archives (NAID <n>) (no known restrictions on publication). Source:
  https://catalog.archives.gov/id/<n>`.
- Goldens: `tests/fixtures/licenses/nara/` (`unrestricted`, `restricted_partly`, `restricted_possibly`,
  `copyright_note`, `donor_restrictions`, `missing_use_restriction`).

## Details and renditions

- `GET /records/search?naId_is=<naId>` with the key; only the record whose `naId` is identical is used, none →
  `clip_not_found`. One query per call.
- Renditions are the record's video digital objects whose `objectUrl` (upgraded from `http://` to `https://`) is on
  `nara-media-001.s3.amazonaws.com`, in record order, with ids `file-1`, `file-2`, …, `container` = the extension and
  `bytes` = `objectFileSize`. Repeated URLs are dropped. Multi-reel films therefore have one rendition per reel:
  `best` picks the largest file and `smallest` the smallest, as the API gives no frame size.

## Images (v0.3)

Lanes: video and image, one lane per request (both share the provider's politeness bucket and the 10,000-queries/month
quota).

- Image search: `typeOfMaterials=Photographs and other Graphic Materials&availableOnline=true` (the value is from the
  `paramMaterials` enum of the API's swagger document, read 2026-12-19; not yet confirmed with a key).
- Media type of a record: `generalRecordsTypes` containing `Moving Images`, or any video file, makes it video; any other
  record with a type or an image file is an image. naIds are unique across types, so ids need no prefix and
  `get_clip_details` infers the type the same way. A record of the other type found in a lane stays in the page as
  unusable (`not an image (moving images record)` / `not a video (no moving images)`).
- Image renditions: digital objects whose file name or URL ends in `jpg`, `jpeg`, `png`, `gif`, `tif` or `tiff`, on the
  same exact host `nara-media-001.s3.amazonaws.com` (`http://` upgraded), ids `file-<n>`, bytes from `objectFileSize`
  (NARA gives no pixel size). `best`/`smallest` pick a web-renderable JPEG/PNG/GIF over a TIFF; the TIFF is reachable by
  its explicit id. No allowlisted file: `image file is not on an allowlisted host`; none at all: `no online image file`.
- Licence: the same `useRestriction` rules, never `us-gov-pd`, nothing cached. Unrestricted photographs get caveats
  `no_endorsement`, `publicity_likeness` (no `music_rights`) and the note "donated or press photographs may still
  contain third-party material". Golden: `tests/fixtures/licenses/nara/image_unrestricted.json`.
- Fixtures `search_photographs.json` and `details_100000101.json` are **synthetic** (see the fixture README).

## Open verification items

- **[verify with key]** the image lane: the `typeOfMaterials` value in practice, the `objectType` strings of image
  files (`Image (JPG)`, `Image (TIFF)` assumed from the swagger examples) and that image files sit on
  `nara-media-001.s3.amazonaws.com` (the swagger example URL `…/arcmedia/media/images/…` does).

All of these come from the swagger document (`https://catalog.archives.gov/api/v2/swagger.json`, read 2026-12-19) and
must be checked with a real key before the constructed fixtures are replaced by recorded ones:

| Item | Status |
|---|---|
| Response shape `body.hits.total.value`, `body.hits.hits[]._source.record` | from the docs' description of `searchAfter`; unverified |
| Record fields (`naId`, `title`, `digitalObjects[]`, `useRestriction{status, note, specificUseRestrictions[]}`, `creators[]`, `productionDates[]`) | from the swagger schemas (`itemAv`, `itemCommon`); unverified, and whether `specificUseRestrictions` holds strings or objects is unknown (both are handled) |
| Video `objectType` / filename extensions | assumed `.mp4`, `.mov`, `.m4v`; unverified |
| Media host | swagger examples show `nara-media-001.s3.amazonaws.com`; only that host is allowlisted (never all of `s3.amazonaws.com`); presidential-library hosts are not |
| Bad-key and over-quota answers | without a key or with a wrong key the API path returns the HTML page with HTTP 200 (seen); a JSON 401/403/429 is the documented API Gateway behaviour and unverified |
| Deep-paging answer past 10,000 | never requested; unverified |
| Error bodies served with HTTP 200 | none known; a body without `body.hits.hits` is treated as one |
| Public page `https://catalog.archives.gov/id/<naId>` | the catalog's record URL form; unverified for video items |
