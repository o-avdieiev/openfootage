# Pexels fixtures (synthetic)

**Every file here is synthetic.** Pexels paused new API key issuance in December 2026, so no key was available and
no request was made to `api.pexels.com`. The files were constructed by hand on 2026-12-19 from the response shapes
in the official API documentation (<https://www.pexels.com/api/documentation/>: the Video and Video File resources,
"Search for Videos" and "Get a Video"). Ids, names and URLs follow the documented patterns but are made up or
illustrative; they are not recordings.

They must be replaced by recorded, trimmed responses once a key exists (the "[verify with key]" step of the v0.2
plan). The key never appears in a fixture.

| File | Stands for | Notes |
|---|---|---|
| `search_page.json` | `GET /v1/videos/search?query=nature&page=1&per_page=3` | three videos (landscape HD, 4K, portrait without a title slug in `url`); `next_page` present |
| `search_empty.json` | `GET /v1/videos/search?query=zzqqxxnotathing&page=1&per_page=10` | no `next_page` |
| `video.json` | `GET /v1/videos/videos/2499611` | adds files the provider must skip: a non-allowlisted `player.vimeo.com` HLS link, an `http://` link and a `null` link |
| `error_401.json` | body assumed for a bad key (HTTP 401) | the documentation does not describe error bodies |

License goldens for this source live in `tests/fixtures/licenses/pexels/` (also synthetic).
