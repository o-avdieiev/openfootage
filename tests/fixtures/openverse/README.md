# Openverse fixtures

Recorded anonymously from `api.openverse.org` on 2026-12-19 (three requests in all: anonymous clients may make only
10 searches a day). Trimmed: `tags` and `fields_matched` removed from every record; the search pages keep 5 and 3 of
their 20 results. No credentials or tokens appear in any file.

| File | Request | Notes |
|---|---|---|
| `search_locomotive.json` | `GET /v1/images/?q=locomotive&page=1&page_size=20&excluded_source=wikimedia,sketchfab,thingiverse&mature=false` | recorded; Flickr results with CC BY, BY-SA, BY-NC and BY-NC-ND 2.0, one 500×330 image; `result_count` 240 (the anonymous depth cap), `page_count` 12 |
| `search_clock_museums.json` | `GET /v1/images/?q=clock&page=1&page_size=20&source=met,sciencemuseum,smk,brooklynmuseum,inaturalist&mature=false` | recorded; Brooklyn Museum CC BY 3.0 records, images on `d1lfxha3ugu3d4.cloudfront.net` |
| `image_flickr.json` | `GET /v1/images/e7ce452b-5f8e-461c-9277-ace5c9954a9a/` | recorded details of the first Flickr result |
| `search_empty.json` | — | synthetic: the documented empty page shape |

Tests derive further cases by editing these records (mature flag, other hosts, missing fields); the token endpoint
answer (`POST /v1/auth_tokens/token/`) is synthetic and follows the documented OAuth client-credentials shape.

License goldens live in `tests/fixtures/licenses/openverse/`: `flickr_cc_by` and `museum_cc_by` are recorded records;
`met_cc0`, `inaturalist_by_nc` and `sampling_plus` are edited copies (synthetic, noted in each file).
