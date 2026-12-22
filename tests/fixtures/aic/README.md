# Art Institute of Chicago fixtures

Recorded on 2026-12-19 from `https://api.artic.edu/api/v1` without a key, with the project's generic User-Agent sent
as both `User-Agent` and `AIC-User-Agent` (no contact). Trimmed: `_score`, `thumbnail.lqip` (base64 GIF), `info` and
`preference` removed; everything else as served.

| File | Request | Notes |
|---|---|---|
| `search_page.json` | `GET /artworks/search?q=cats&page=1&limit=10&fields=<FIELDS>&query[term][is_public_domain]=true` | 10 public-domain works, total 62,347; record 3 (`2990`) has no image |
| `artwork_51719.json` | `GET /artworks/51719?fields=<FIELDS>` | public domain, 2928×2250 |
| `artwork_28067.json` | `GET /artworks/28067?fields=<FIELDS>` | *The Old Guitarist*: `is_public_domain: false`, copyright notice |
| `error_deep_paging.json` | `GET /artworks/search?q=cats&page=11&limit=100&…` | HTTP 403 body past the 1,000-record cap |
| `error_not_found.json` | `GET /artworks/999999999` | HTTP 404 body |
| `search_empty.json` | **synthetic** | a nonsense `q` still matched every public-domain work live (total 62,347), so the empty page was built by hand in the documented shape |

License goldens live in `tests/fixtures/licenses/aic/` (two recorded, two synthetic variants; each file says which).
