# Unsplash (`unsplash`)

Status: implemented (v0.3), images only, **unverified against the live API**. Needs a free access key in
`OPENFOOTAGE_UNSPLASH_API_KEY`; without it the source is disabled (`missing API key: set OPENFOOTAGE_UNSPLASH_API_KEY`).

> Built from the official API documentation (<https://unsplash.com/documentation>, read 2026-12-19) with synthetic
> fixtures constructed from the documented response shapes. No request was made to `api.unsplash.com`. Items marked
> **[verify with key]** must be checked, and the fixtures replaced by recorded responses, once a key exists.

## Getting a key

Create an account at <https://unsplash.com/join>, then a new application at
<https://unsplash.com/oauth/applications/new>, and copy its **Access Key**. New applications are in demo mode (50
requests per hour); "Apply for Production" raises this to 1,000 per hour. Set the key in the MCP client's `env` block;
never commit it.

## Terms of use and API guidelines

API Terms (<https://unsplash.com/api-terms>, the `terms_url`; it answered HTTP 401 to a scripted request, so the URL is from the documentation **[verify]**) and the API guidelines:

- **Hotlink**: use the image URLs the API returns. Every rendition is built from the photo's `urls.raw` on
  `images.unsplash.com`, keeping its `ixid` parameter (the documentation requires it for all resizing).
- **Trigger a download** for every download: `resolve_download` GETs the photo's `links.download_location`
  (authenticated, never cached; falls back to `https://api.unsplash.com/photos/<id>/download` when the link is not on
  `api.unsplash.com/photos/`) before it returns the download target. If the tracking call fails, the download is not
  handed out. The call counts toward the hourly quota. Following the documentation ("This endpoint is not to be used
  … to direct the user to the downloaded photo"), the file itself comes from the photo's own URL, not from the `url`
  in the tracking answer.
- **Attribute** Unsplash and the photographer: `attribution_text` reads
  `"<title>" — photo by <name> on Unsplash (Unsplash License). Source: <photo page>`. The guidelines also ask for a
  link to the photographer's profile (`https://unsplash.com/@<username>`); hits carry `creator` and `page_url`, the
  profile link has to be added by hand.
- Do not replicate Unsplash's core experience (a competing image service).

## Rate limits and politeness

- Demo 50 requests/hour, production 1,000/hour; only `api.unsplash.com` requests count, image requests do not.
- One request at a time, at least 1 s apart; at most two native pages per search window.
- Auth: `Authorization: Client-ID <key>` and `Accept-Version: v1` headers (never logged or part of the cache key).
  HTTP 401 → `api_key_rejected`. HTTP 403 → `rate_limited` (Unsplash answers an exhausted quota with 403 "Rate Limit
  Exceeded") **[verify with key]**.

## Search mapping

- `GET https://api.unsplash.com/search/photos?query=<q>&page=<n>&per_page=<size>&content_filter=high` (page size ≤ 30;
  `content_filter=high` always). `orientation` is passed on: `landscape`, `portrait`, `square` → `squarish`
  (`ServerFilter.ORIENTATION`; the service still checks every hit).
- No deep-paging cap is documented (`max_offset` unset) **[verify with key]**. Exhausted when `page ≥ total_pages`
  or the page is short; `total` = `total`.
- Clip: `clip_id` = `id`; `title` = `description`, else `alt_description`, else `Unsplash photo <id>`; `creator` =
  `user.name`, else `user.username`; `page_url` = `links.html` when on `https://unsplash.com/`, else
  `https://unsplash.com/photos/<id>`; `width`/`height`; `date` = `created_at` (date part); `thumbnail_url` =
  `urls.small` or `urls.thumb` (HTTPS on `images.unsplash.com`). `duration_s` is null.
- Unusable placeholders (never dropped): unparseable records, ids outside `[A-Za-z0-9_-]{6,32}`, and photos whose
  `urls.raw` is not HTTPS on `images.unsplash.com`.

## Details and renditions

- `GET https://api.unsplash.com/photos/<id>`. HTTP 404 or another id → `clip_not_found`.
- Renditions, all JPEG built from `urls.raw` with `fm=jpg&q=85`: `full` (full size), `w3840` and `w1920` (only when
  the photo is wider; height scaled). Download host: `images.unsplash.com` only **[verify with key]**.

## License mapping

- Every free photo: `LicenseRef-openfootage-unsplash-license`, basis `platform-license`, confidence `source-default`;
  commercial use and edits allowed, `attribution_required: true` (the licence itself asks for no credit, the API
  guidelines do).
- Caveats: `publicity_likeness`, `trademark_insignia`, `no_endorsement`. `source_statement`: "Unsplash License: free
  to use, commercial included; no sale without significant modification; no compiling to replicate a similar or
  competing service."
- **Unsplash+ (premium)**: a photo with `premium: true` or `plus: true` is **unknown** (not covered by the free
  licence; statement "Unsplash+ (premium) photo: not covered by the free Unsplash License.") and offers no files.
- **Free must be stated**: a photo counts as free only with an explicit `premium: false` or `plus: false` *and* a file
  on `images.unsplash.com`. Otherwise it is unknown, unusable in search and offers no files. The field names are not in
  the documentation **[verify with key]**: if the live API omits them, every Unsplash hit stays hidden (`filtered`)
  and the search carries a `license_flag_missing` warning, until the mapping is adjusted to what it does send.
- Goldens: `tests/fixtures/licenses/unsplash/` (`plain`, `premium`, `no_user`; synthetic).

## Open verification items

Everything marked **[verify with key]**: 403 vs rate limit, premium flag names, deep-paging behaviour, image host.
`tests/live/test_live_unsplash.py` skips without a key; when it runs it triggers one download-tracking call.
