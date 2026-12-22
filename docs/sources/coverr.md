# Coverr (`coverr`)

Status: implemented (v0.3), video only. Enabled by default when `OPENFOOTAGE_COVERR_API_KEY` is set; without it the
source is disabled with `missing API key: set OPENFOOTAGE_COVERR_API_KEY`. **Built from the official documentation
with synthetic fixtures; not yet verified against the live API.**

## Getting a key

The documentation offers two routes: create an app at <https://coverr.co/developers> (needs a Coverr account; the key
is issued at once), or email `team@coverr.co` describing the use case. Set the key in the MCP client's `env` block;
never commit it.

## Terms of use

- Coverr License: <https://coverr.co/license> (the `terms_url`, dated 2026-12-14). Free for commercial use; no
  resale, giving away or re-uploading the files as they are; no YouTube Content ID claims on Coverr footage; no
  competing stock library or AI service; no AI training; no bulk downloading (also through the API). Logos and
  trademarks are not licensed; Coverr holds model releases but does not share them.
- **Credit (free Demo API tier).** The licence asks for one "Videos by Coverr (coverr.co)" credit per post, in the
  description or caption (not per clip, not on screen); the API docs also ask apps for one visible "Videos by
  Coverr" link with a `utm_source`. Production keys (Pro and higher) need no credit. openfootage cannot know the
  tier, so the licence says `attribution_required: true` and the attribution line names Coverr.
- Premium items are watermarked previews without a premium (Production) key and "not licensed for any use";
  "Sponsored by" Shutterstock, iStock and PremiumBeat items are not covered by the Coverr License.

## Rate limits and politeness

Demo keys: 50 requests per hour; Production: 2,000 per hour. One request at a time, at least 1 s apart. Each search
window is one or two requests and each details call one more, so a Demo key allows roughly 20 searches and
downloads per hour.

## Search mapping

- `GET https://api.coverr.co/videos?query=<query>&page=<n, zero-based>&page_size=<size>&filter=is_premium:false`
  with header `x-api-key: <key>` (the documentation's recommended method; the key never goes in the URL).
  `urls` is not requested in search.
- Page size cap is undocumented (default 20); `max_page_size=50` until verified. No deep-paging cap documented.
- A page is exhausted when short or when `page + 1 ≥ pages`. `total` = `total`.
- Clip: `clip_id` = `id`; `title`; `description`; `duration_s` = `duration`; `width`/`height` = `max_width`/
  `max_height`; `thumbnail_url` = `thumbnail` (else `poster`) on `storage.coverr.co`; `date` = `published_at` (date
  part); `page_url` = `https://coverr.co/videos/<slug>` when the record carries a `slug`, else
  `https://coverr.co/videos/<id>` (site pages use `<title-slug>-<short id>`; whether the API returns a slug is
  **[verify with key]**).

## License mapping

| Evidence | Result |
|---|---|
| `is_premium: false` and no other flag | `LicenseRef-openfootage-coverr-license`, basis `platform-license`, `source-default`; commercial use and derivatives true, attribution true; caveats `publicity_likeness`, `trademark_insignia`, `no_endorsement` |
| `is_ai_generated: true` | adds the `ai_generated` caveat (hidden by default by `exclude_ai_generated`) |
| `is_premium`/`premium` or any sponsored/partner flag (`is_sponsored`, `sponsored`, `sponsor`, `is_partner`, `partner`) set | unknown, and details offer no renditions |
| `is_premium` missing or not the literal `false` | unknown, unusable in search, no renditions: only an explicit flag shows that an item is free. If the live API omits it, every hit stays hidden and the search carries a `license_flag_missing` warning |

Goldens: `tests/fixtures/licenses/coverr/` (synthetic).

## Renditions

From `urls` on `GET /videos/<id>` (always present on a single video): `mp4` = `mp4_download` (else `mp4`; same file
with `Content-Disposition`, which Coverr counts as a download) with `max_width`/`max_height`, and `preview` =
`mp4_preview` (low resolution). Host `storage.coverr.co`. URLs carry a `token` query parameter, which is redacted in
logs; they change at midnight UTC.

## Open items ([verify with key])

- Response field names for `is_premium`, `is_ai_generated` and sponsored items in the video object; the page size
  cap; error bodies; whether `slug` is returned.
- Whether `mp4_download` with a Demo key is watermarked: the docs say "original renditions of any video" are
  watermarked without a premium key. If so, Demo downloads would be unusable and the provider must use another URL.
- `PATCH /videos/<id>/stats/downloads` (recommended, not required) is not called: the shared HTTP client has no
  PATCH method, and using `mp4_download` already registers the download according to the docs.
