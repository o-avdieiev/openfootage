# Cleveland Museum of Art fixtures

Recorded on 2026-12-19 from `https://openaccess-api.clevelandart.org/api/artworks/` without a key, with the
project's generic User-Agent. Trimmed to the requested `fields`; `creators[]` keep only `id`, `name`, `description`,
`role`; `images` keep only `web`, `print`, `full`. Sizes arrive as strings and are kept as served.

| File | Request | Notes |
|---|---|---|
| `search_page.json` | `GET /api/artworks/?q=cats&cc0=1&has_image=1&limit=10&skip=0&fields=<FIELDS>` | 10 CC0 works, total 68 |
| `artwork_441847.json` | `GET /api/artworks/441847?fields=<FIELDS>` | CC0, web/print JPEG and full TIFF |
| `artwork_166815.json` | `GET /api/artworks/166815?fields=<FIELDS>` | `share_license_status: "Copyrighted"`, copyright statement, no images |
| `search_empty.json` | `GET /api/artworks/?q=zzqqxxnotathingqq&cc0=1&has_image=1&limit=10&skip=0` | total 0 |
| `error_not_found.json` | `GET /api/artworks/999999999` | HTTP 404 body |

License goldens live in `tests/fixtures/licenses/cleveland/`.
