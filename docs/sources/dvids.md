# DVIDS (`dvids`)

Status: implemented (v0.2) from the official API documentation; **not yet verified with a live key**. Enabled by
default once `OPENFOOTAGE_DVIDS_API_KEY` is set; without it the source is disabled with
`missing API key: set OPENFOOTAGE_DVIDS_API_KEY`.

DVIDS (Defense Visual Information Distribution Service) is the US Department of War's media hub: video from the
Army, Navy, Air Force, Marines, Coast Guard, Space Force, National Guard and joint commands, with direct MP4 files.

## Getting a key

Register at <https://www.dvidshub.net/member/registration>, then create an API key in the account's API section
(see <https://api.dvidshub.net/docs>). The key goes in the MCP client's `env` block as `OPENFOOTAGE_DVIDS_API_KEY`;
never commit it.

## Terms of use

- API terms: <https://api.dvidshub.net/docs/tos> (the `terms_url`; checked 2026-12-19). They state that all media and
  information reachable through the API is free for commercial use, require attribution to DVIDS, forbid
  circumventing usage quotas, and allow caching as long as cached results are kept up to date (an asset that is
  unpublished must be purged; the asset endpoint answers HTTP 403 for it).
- Content copyright: <https://api.dvidshub.net/docs/copyright>. Media is produced by the DoD or a federal agency and is
  in the public domain **unless another copyright status is indicated**; it may not imply DoD endorsement; credit to
  the producing journalist is requested.
- Commercial use also requires the DoW non-endorsement statement (kept in `source_statement`) and obscuring
  distinctive military markings and insignia where they could imply endorsement.

## Rate limits and politeness

- No published quota; DVIDS may set one. openfootage keeps at most 2 concurrent requests and 0.5 s between requests.
- Authentication is the `api_key` query parameter (redacted in logs, errors and cache keys). Responses of the asset
  endpoint embed the key in `hls_url` and `closed_caption_urls`; the provider ignores those fields, and the in-memory
  cache that holds the raw response is never written to disk or logged.
- Keys can be bound to an origin and answer 403 elsewhere (documented); a server-side call sends no `Origin`.
  **[verify with key]** that such a call works.

## Search mapping

- `GET https://api.dvidshub.net/search?api_key=…&q=<query>&type=video&page=<n>&max_results=<size>&thumb_width=640&short_description_length=300`
  (`max_results` ≤ 50), served as an offset window through at most two native pages.
- Server-side filters: `hd=1` when `min_height ≥ 720` (DVIDS "HD" means at least 1280×720 **and** 6000 kbps, so this
  is stricter than the filter and can drop some 720p clips), `from_duration`/`to_duration` in whole seconds (rounded
  outwards). The service re-applies every filter.
- **Deep-paging trap.** If `page * max_results` exceeds 1,000, DVIDS silently returns the *last valid page* instead of
  an error (documented). The provider never requests a page that ends past 1,000: such a page is exhausted with a
  `deep_paging_limit` warning. A page that ends exactly at 1,000 is the last one; it carries the warning when it is full
  and `total_results` is unknown or at least 1,000. `max_offset` is 1,000. With page sizes that do not divide 1,000
  the results between the last whole page and 1,000 are not reachable.
- A page is exhausted when it has fewer records than `max_results`. `total` = `page_info.total_results`.
- Errors: HTTP 401/403 → `api_key_rejected` (the documented 403 covers a missing, invalid or origin-mismatched key);
  HTTP 400 (`{"errors": [...]}`) → `upstream_error`; 503 is retried. A body with an `errors` element or without a
  `results` list is treated as an error even with HTTP 200, retried and never cached.
- Clip: `clip_id` = the number of `video:<n>` (the provider adds `video:` back; numeric ids stay filename-safe on
  Windows). Records of another type, with another id shape or that do not parse become unusable placeholders.
  `title` (falls back to `DVIDS video <n>`), `description` = `short_description` (HTML stripped),
  `duration_s` = `duration` (seconds), `width`/`height` if present (documented for images only, so usually unknown in
  search), `thumbnail_url` = `thumbnail` (a URL in search, `{url, width, height}` in the asset; HTTPS only),
  `page_url` = `url` when it is on `https://www.dvidshub.net`, else `https://www.dvidshub.net/video/<n>`,
  `creator` = first `credit` (a string in search; `[{name, rank}]` in the asset, shown as `rank name`) else
  `unit_name` else `DVIDS`, `date` = `date[:10]`.

## License mapping

DVIDS publishes no licence field. The "PUBLIC DOMAIN" label is on the web page only. **[verify with key]** whether the
asset JSON carries any rights field; if so, add it as per-item evidence.

- Default: id `LicenseRef-openfootage-us-gov-pd`, basis `us-gov-work`, confidence `inferred`,
  `jurisdiction_note` = the US government work note, caveats `trademark_insignia`, `no_endorsement`,
  `publicity_likeness`, `source_statement` = the DoW non-endorsement statement.
- Restrictive evidence always wins over the federal default:
  - Credits (`credit` names, `unit_name` and every "courtesy (of) …" segment of the title and descriptions) go through
    `licenses.credit_caveats`: curated non-government organisations add `third_party_content`, JPL/Caltech add
    `contractor_made`.
  - A "courtesy (of) …" segment adds `third_party_content` unless every part of it (split on `/ , ; &` and "and")
    names the US government: a branch, `U.S.`/`United States`, a department, DoD/DoW, NASA, a unit word (Division,
    Brigade, Wing, Fleet, Command, …), service members (Soldiers, Sailors, Airmen, Guardians), or a ship prefix, and no
    company or institution word (Inc, LLC, Productions, Films, Studios, Records, University, News, …).
    "Courtesy photo/video" without a government name is third-party.
  - Allied, foreign and multinational bodies share the branch words ("Royal Australian Navy", "Japan Ground
    Self-Defense Force", "NATO Allied Air Command"), so a credit, `unit_name` or courtesy part with a foreign marker
    (Royal, HMS/HMAS, British, Japanese, Self-Defense, Korean, NATO, Allied, Multinational, Ministry, a nationality
    adjective, …) is `third_party_content` and is named in the credit line. A name that starts with `U.S.`/`US…`/
    `United States` ("U.S. Forces Japan", "USS …") stays a US unit.
  - Either caveat turns the licence into `LicenseRef-openfootage-gov-hosted` (basis `agency-policy`, commercial use
    unknown, confidence `inferred`); the credit line then names the flagged credit or the courtesy party and never says
    "public domain".
  - A copyright notice (`©`, `(c) <year>`, "copyright" not negated) in the title or descriptions makes the licence
    `unknown` with `third_party_content` and the excerpt around the notice as `source_statement`.
- Attribution: `"<title>" — courtesy <rank name>, via DVIDS (public domain, US government work). Source: <page>`.
- Goldens: `tests/fixtures/licenses/dvids/` (`plain_pd`, `contractor_credit`, `copyright_in_description`,
  `courtesy_third_party`).

## Details and renditions

- `GET https://api.dvidshub.net/asset?api_key=…&id=video:<n>&thumb_width=640` → `{"results": {...}}`. The record must
  be `video:<n>` of type `video`, else `clip_not_found`. HTTP 403 whose `errors` mention the API key and HTTP 401 →
  `api_key_rejected`; any other 403 (unpublished asset) or 404 → `clip_not_found`.
- `description` (full text, at most 500 characters) replaces the short description; `width`/`height` of the clip are
  those of the largest file.
- Renditions are the `files[]` entries with a video `type` (`video/mp4` → `mp4`, `video/quicktime` → `mov`, else the
  URL extension), HTTPS (`http://` is upgraded) on `d34w7g4gy10iej.cloudfront.net` only (bare `cloudfront.net` is
  never allowed). Id `"<height>p-<bitrate>"` (e.g. `720p-9173`), else `file-<index>`; duplicates are dropped. `hls_url`
  is ignored. `best` = largest frame then bytes (the original upload), `smallest` = fewest bytes.

## Images (v0.3)

Lanes: video and image, one lane per request (shared politeness bucket and deep-paging cap).

- Search: the same `GET /search` with `type=image`; `hd`, `from_duration` and `to_duration` are sent only in the video
  lane. `orientation` is passed upstream in both lanes as the documented `aspect_ratio=landscape|portrait|square`
  (`server_side_filters` now lists `orientation`; the service re-checks it).
- Clip ids: `image-<n>` for `image:<n>` assets; video ids stay the bare number, so v0.2 ids and sidecars remain valid.
  `get_clip_details` reads the prefix and asks `GET /asset?id=image:<n>`; the answer must carry exactly that id.
  A result of another type in a lane (`video:` in the image lane, `graphics:` …) is unusable (`not an image (video)`).
- Fields (documented, Search API and Asset API pages, read 2026-12-21): search results carry `width`/`height` (ints)
  and `aspect_ratio`; the asset carries `image` (full-resolution URL, documented example on
  `d34w7g4gy10iej.cloudfront.net/photos/…`, the same exact host as the video files) and `dimensions` (`width`/`height`
  as strings). Page URL `https://www.dvidshub.net/image/<n>/…`.
- Rendition: one, id `original`, from `image` (`http://` upgraded), container from the extension (`jpg`, `png`, `gif`,
  `webp`, `tif`), width/height from `dimensions`. No file on the allowlisted host: `no image file on an allowlisted
  host`. Thumbnails (`d1ldvf68ux039x.cloudfront.net`) are never download targets.
- Licence: identical to video: US government work inferred; contractor, allied/foreign, courtesy or other third-party
  credits downgrade it; a copyright notice gives unknown; DoW non-endorsement statement as `source_statement`.
  Golden: `tests/fixtures/licenses/dvids/image_plain_pd.json` (the documented `image:366678` example).

## Open verification items ([verify with key])

- Image lane: whether the full-size `image` URL is always on `d34w7g4gy10iej.cloudfront.net` (only the documented
  example shows it), whether search results ever omit `width`/`height`, and whether `aspect_ratio` filtering matches
  the docs. `search_images.json` is partly synthetic (see the fixture README).

| Item | Status |
|---|---|
| Server-side call without `Origin` with a real key | unverified |
| Video search results: `credit` shape (string documented), `width`/`height` presence, `thumbnail` with `thumb_width=640` | unverified; both credit shapes handled |
| `files[].src` hosts beyond `d34w7g4gy10iej.cloudfront.net` (documented in the asset example) | unverified |
| Rights field in the asset JSON | none documented |
| Body of the 403 for an unpublished asset (assumed not to mention "API key") | unverified |
| Whether `page_info.total_results` is capped at 1,000 | unverified (the `/asset/related` example shows exactly 1,000) |
| 403 bodies for a missing or malformed key | verified 2026-12-19: `{"errors": ["Bad Request - No API key was provided"]}`, `{"errors": ["Bad Request - API key is not in a valid format"]}` |
| Deep-paging behaviour past 1,000 | documented; the provider never requests it |
