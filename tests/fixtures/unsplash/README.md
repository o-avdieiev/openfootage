# Unsplash fixtures (synthetic)

**Every file here is synthetic.** No Unsplash key was available and no request was made to `api.unsplash.com`. The
files were constructed on 2026-12-19 from the response shapes in the official API documentation
(<https://unsplash.com/documentation>: "Search photos", "Get a photo", "Track a photo download", "Error messages").
Ids, names and URLs follow the documented patterns but are made up. `premium`/`plus` are not in the documentation;
they are assumed field names for Unsplash+ photos **[verify with key]**.

| File | Stands for | Notes |
|---|---|---|
| `search_page.json` | `GET /search/photos?query=train&page=1&per_page=3&content_filter=high` | 6000×4000 with description, portrait with only `alt_description`, square without user name |
| `search_empty.json` | `GET /search/photos?query=zzqqxx…` | no results |
| `photo.json` | `GET /photos/Ab3dEf9GhIj` | first search result in full |
| `download.json` | `GET /photos/Ab3dEf9GhIj/download?ixid=…` | the tracking endpoint's `{"url": …}` answer (unused for the download itself) |
| `error_401.json` | body for an invalid access key (HTTP 401) | documented `errors` array |

Replace with recorded, trimmed responses once a key exists. The key never appears in a fixture. License goldens live
in `tests/fixtures/licenses/unsplash/` (also synthetic).
