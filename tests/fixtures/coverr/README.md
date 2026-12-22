# Coverr fixtures (synthetic)

**Every file here is synthetic.** No Coverr API key was available and no account was registered, so no request was
made to `api.coverr.co`. The files were constructed by hand on 2026-12-21 from the response shapes in the official
API documentation (<https://api.coverr.co/docs/videos/>: "List videos", "Get a video", "Video signed urls"). The
first hit and its `urls` follow the documentation's own example; the other ids, titles and storage paths are made
up. `is_premium` and `is_ai_generated` are documented as filter keys; their presence in the video object, and the
name of any sponsored flag, are assumptions. The `token` values are placeholders, never a real token.

They must be replaced by recorded, trimmed responses once a key exists (the "[verify with key]" step of the v0.3
plan). The key never appears in a fixture.

| File | Stands for | Notes |
|---|---|---|
| `search_page.json` | `GET /videos?query=…&page=0&page_size=3&filter=is_premium:false` | three hits: plain, vertical AI-generated, premium |
| `search_empty.json` | `GET /videos?query=zzqqxxnotathing&page=0&page_size=20` | |
| `video_S1YbPl1NfI.json` | `GET /videos/S1YbPl1NfI` | `urls` always present on a single video |
| `error_401.json` | body assumed for a bad key | the documentation does not describe error bodies |

License goldens for this source live in `tests/fixtures/licenses/coverr/` (also synthetic).
