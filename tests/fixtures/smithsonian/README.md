# Smithsonian Open Access fixtures

Recorded from `api.si.edu` on 2026-12-19 with the public api.data.gov `DEMO_KEY` (two requests; the key is not in any
file and is never a default). Trimmed: `indexedStructured`, most `freetext` groups, accessibility fields and record
hashes removed; `notes` cut to two entries of ≤ 160 characters; the search keeps 3 of 5 rows.

| File | Request | Notes |
|---|---|---|
| `search_locomotive.json` | `GET /openaccess/api/v1.0/search?q=locomotive AND online_media_type:Images AND media_usage:CC0&start=0&rows=5` | recorded; NMAH rows (no `record_link`; one with three images incl. a TIFF) and a Cooper Hewitt row with `objectRights` "CC0" and a `record_link`; `rowCount` 2334 |
| `content_john_bull.json` | `GET /openaccess/api/v1.0/content/ld1-1643399486815-1643399503405-0` | recorded details of the second row |
| `search_empty.json` | — | synthetic: the recorded shape with no rows |
| `error_403.json` | — | synthetic: api.data.gov's documented `API_KEY_INVALID` body |

License goldens live in `tests/fixtures/licenses/smithsonian/` (`nmah_cc0` and `cooper_hewitt_cc0` recorded rows;
`usage_conditions` a synthetic edit).
