# DVIDS fixtures

Fixtures for the `dvids` provider tests. No API key was available when they were made (2026-12-19), so most are
**constructed from the documented schema** at <https://api.dvidshub.net/docs/search_api> and
<https://api.dvidshub.net/docs/asset_api>. Replace the synthetic ones with recorded, trimmed responses once a key
exists (the "[verify with key]" step of the v0.2 plan). Keys never enter fixtures: they appear as `REDACTED`.
Third-party metadata in these files belongs to its authors and is not covered by the project's license.

| File | Origin | Notes |
|---|---|---|
| `search_video.json` | **synthetic** | Shape of `GET /search?type=video` built from the documented fields and the video record in the `/asset/related` example (`video:638996`). Records `900101`–`900109` are invented. `900103` is credited to Lockheed Martin with a "courtesy of" description; `900104` carries a `©` notice. `thumbnail` paths imitate the documented pattern with `640w_q95.jpg`. |
| `search_empty.json` | **synthetic** | `page_info` with zero results and an empty `results` list. |
| `asset_video_284392.json` | documented example | The `GET /asset?id=video:284392` response shown on the Asset API page, copied verbatim except that the documentation's placeholder key `key-XXXXXXXXXXXXX` (in `hls_url` and `closed_caption_urls`) is replaced with `REDACTED`. |
| `error_403_no_key.json` | recorded | Body of the HTTP 403 for `GET /search?q=apollo&type=video&max_results=2` without `api_key`, 2026-12-19. |
| `error_403_bad_key.json` | recorded | Body of the HTTP 403 for `GET /asset?id=video:284392&api_key=invalid-test`, 2026-12-19. |
| `error_400.json` | **synthetic** | The documented `errors` element of an HTTP 400 (message text invented). Also used as an HTTP-200 error body. |

Not yet seen live (no key): the body of an HTTP 403 for an unpublished asset, whether video search results carry
`width`/`height`, and whether `credit` in search is ever a list.

License goldens for this source live in `tests/fixtures/licenses/dvids/`. Each holds a `note` (documented example or
synthetic record), the record as `input` and the expected `License`.

## Image lane (v0.3)

| File | Origin | Notes |
|---|---|---|
| `search_images.json` | documented example + **synthetic** | Results 1–2 are the two `type=image` results of the Search API page example (copied verbatim); `image:900201`–`900204` are invented: a Lockheed Martin "courtesy" photo, a Royal Australian Navy credit, a `©` notice, a portrait photo. |
| `asset_image_366678.json` | documented example | The `GET /asset?id=image:366678` response body shown on the Asset API page (2026-12-21), verbatim. It has no `type` field; `dimensions` are strings. |
