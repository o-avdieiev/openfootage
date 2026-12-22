# Openverse (`openverse`)

Status: implemented (v0.3), images only. Needs a registered Openverse API client in
`OPENFOOTAGE_OPENVERSE_CLIENT_ID` and `OPENFOOTAGE_OPENVERSE_CLIENT_SECRET`; without the secret the source is disabled
(`missing API key: set OPENFOOTAGE_OPENVERSE_CLIENT_SECRET`), and a missing id raises `missing_api_key` naming
`OPENFOOTAGE_OPENVERSE_CLIENT_ID`.

Recorded anonymously on 2026-12-19 (three requests: two searches and one details call). Authenticated behaviour
(token endpoint answers, page size and depth for a registered client) is built from the documentation and marked
**[verify with key]**.

## Getting a client

```sh
curl -X POST https://api.openverse.org/v1/auth_tokens/register/ \
  -H 'Content-Type: application/json' \
  -d '{"name": "openfootage-<you>", "description": "Personal footage search tool", "email": "<you>"}'
```

Save `client_id` and `client_secret` from the answer and click the verification link in the email (unverified
clients keep anonymous limits). Set both in the MCP client's `env` block; never commit them.

## Terms of use

Openverse Terms of Service (<https://docs.openverse.org/terms_of_service.html>, effective 5 May 2022, read
2026-12-19; the `terms_url`):

- Respect rate limits and registration requirements; do not scrape the catalogue or spread requests over machines to
  get around limits.
- Respect the terms of the content and of the platforms hosting it, including proper attribution of CC works.
- Openverse "does not verify its licensing status": every licence is the source's claim. This is why only
  institutional sources get `collection-default` confidence (below).
- A product built on the API must say it was made with Openverse and is not endorsed or certified by Openverse.
  openfootage's README credits each source; this page is the notice for Openverse.

## Rate limits and politeness

- Anonymous limits, seen in live response headers on 2026-12-19: burst 100/min, sustained 1,000/day, **search
  10/day** (`x-ratelimit-limit-anon_search: 10/day`). Registered client limits are higher **[verify with key]**.
- One request at a time, at least 1 s apart; at most two native pages per search window. HTTP 429 →
  `rate_limited`.
- Auth: `POST https://api.openverse.org/v1/auth_tokens/token/` with the form
  `grant_type=client_credentials&client_id=…&client_secret=…` (sent with `post_form`: never cached or logged). The
  bearer token is kept in memory until `expires_in − 60 s` (an hour when `expires_in` is missing) and renewed once
  when a request answers HTTP 401. A token endpoint answer of 400/401/403, or a second 401, → `api_key_rejected`
  **[verify with key: exact status of an invalid or unverified client]**.

## Search mapping

- `GET https://api.openverse.org/v1/images/?q=<query>&page=<n>&page_size=<size>&mature=false&excluded_source=wikimedia,sketchfab,thingiverse`
  (page size ≤ 20). `excluded_source` was accepted live (HTTP 200). Commons is excluded because it is searched
  directly with reviewed per-file licences; Sketchfab and Thingiverse are 3D models.
- `license_type=commercial` is added when the caller asks for commercially usable items only
  (`ServerFilter.LICENSE`); the service applies its own licence filter anyway.
- Depth: anonymous requests may not page past 240 results (`page × page_size ≤ 240`; the recorded `result_count` is
  capped at 240). The provider never requests past it and reports `deep_paging_limit`; an HTTP 400 whose body
  mentions the depth is mapped the same way. The registered depth **[verify with key]**.
- Exhausted when `page ≥ page_count` or the page is short. `total` = `result_count`.
- Clip: `clip_id` = the UUID `id`; `title` = `title` (HTML stripped), else `Openverse image <id>`; `creator`;
  `width`/`height`; `thumbnail_url` = the Openverse `thumbnail` proxy URL (HTTPS only); `page_url` =
  `foreign_landing_url` when HTTPS, else `https://openverse.org/image/<id>`. `duration_s` is null.
- Unusable placeholders (never dropped): records that fail to parse or have a non-UUID id; `mature: true`
  (sensitive results are never requested); records whose image `url` is not HTTPS on an allowlisted host.

## Details and renditions

- `GET https://api.openverse.org/v1/images/<uuid>/` with the bearer token. HTTP 404, another id or a mature record →
  `clip_not_found`.
- One rendition `image`: the source's own `url` (Openverse links to the origin), container from `filetype`, else the
  URL extension (`jpg`, `png`, `gif`, `webp`, `tif`, `svg`); width/height; `bytes` from `filesize` when known. An
  unknown container or host gives no rendition.
- Download hosts (exact hosts from recorded responses): `live.staticflickr.com` (Flickr; often only 500–1024 px, so
  `min_width` filters them) and `d1lfxha3ugu3d4.cloudfront.net` (Brooklyn Museum). Other sources' hosts
  (`images.metmuseum.org`, `ids.si.edu`, …) are unusable until recorded **[verify with key: record hosts over ≥ 20
  queries and add the exact hosts]**.

## License mapping

- Per item, never a constant. `license` + `license_version` map to `CC-<CODE>-<version>` (`by`, `by-sa`, `by-nc`,
  `by-nc-sa`, `by-nd`, `by-nc-nd`; versions 1.0–4.0), `cc0` → `CC0-1.0`, `pdm` → Public Domain Mark.
- `license_url` must be a recognised Creative Commons URL that names the same licence; a contradicting or
  unrecognised URL makes the licence unknown (restrictive evidence wins; nothing Openverse reports is trusted unless it
  maps cleanly). `sampling+`, `nc-sampling+` and unknown codes or versions → unknown. NC and ND licences keep
  `commercial_use: false` / `derivatives_allowed: false`.
- Confidence: `collection-default` for institutional sources (`met`, `smithsonian_*`, `nasa`, `clevelandmuseum`,
  `brooklynmuseum`, `rijksmuseum`, `sciencemuseum`, `smk`, `museumsvictoria`, `nypl`, `wellcome_collection`,
  `finnish_*`, `national_museum_of_finland`, `digitaltmuseum`, `bib_gulbenkian`, `europeana`, `katmai_nps`);
  `uploader-asserted` for every other source (Flickr, WordPress, rawpixel, iNaturalist, …): Openverse does not verify
  licences and Flickr CC uploads can be licence laundering.
- `attribution_text` is generated (TASL) from `title`, `creator`, the licence and the landing page; Openverse's own
  `attribution` string is kept as `source_statement` (for unknown licences, prefixed with the unmapped code).
- Goldens: `tests/fixtures/licenses/openverse/` (`flickr_cc_by`, `museum_cc_by` recorded; `met_cc0`,
  `inaturalist_by_nc`, `sampling_plus` synthetic edits).

## Open verification items

Registered-client limits, page size and depth; token endpoint error statuses; download hosts beyond Flickr and the
Brooklyn Museum. `tests/live/test_live_openverse.py` skips without the client id and secret.
