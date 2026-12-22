# National Archives Catalog API v2 fixtures

**All fixtures here are synthetic.** No API key was available when the `nara` provider was written (keys are issued
by email), so every JSON file is constructed from the documented schema in the swagger document
`https://catalog.archives.gov/api/v2/swagger.json` (read 2026-12-19): the `itemAv` / `itemCommon` / `digitalObject` /
`useRestriction` schemas and the `body.hits.hits` shape named in the `searchAfter` parameter description. NAIDs
100000001–100000010, titles, creators and file names are invented. Replace them with recorded, trimmed responses
(key shown as `REDACTED`, never stored) once a key exists; see the open verification items in
`docs/sources/nara.md`. The generator script was not kept: edit the JSON directly.

| File | Stands for | Contents |
|---|---|---|
| `search_moving_images.json` | `/records/search?q=…&typeOfMaterials=Moving Images&availableOnline=true&page=1&limit=10` | 10 records: unrestricted federal film (video + JPG), `Restricted - Partly` newsreel with a `Copyright` restriction, `Unrestricted` with a `©` note, `Restricted - Possibly`, `Unrestricted` with `Donor Restrictions`, no `useRestriction` (`.m4v`), JPG only, video on a non-allowlisted `http://` host, a two-reel film with an `http://` duplicate, an unrestricted Coast Guard film; `total.value` 1834 |
| `search_empty.json` | a search with no results | `hits: []`, `total.value` 0 |
| `details_100000001.json`, `details_100000009.json` | `/records/search?naId_is=<n>` | one record each, copied from the search page |
| `error_forbidden_403.json` | API Gateway answer to a wrong key | `{"message": "Forbidden"}` (documented AWS behaviour, unverified for NARA) |
| `error_quota_429.json` | API Gateway answer over the usage-plan quota | `{"message": "Limit Exceeded"}` (unverified) |
| `error_200.json` | an error body served with HTTP 200 | invented; NARA has none documented |

Recorded fact (2026-12-19, two unauthenticated requests): without a key, and with an invalid `x-api-key`, the API
path answers HTTP 200 `text/html` with the catalog's single-page-app HTML (`x-cache: Error from cloudfront`). The
tests use a short HTML string for it instead of storing the page.

License goldens live in `tests/fixtures/licenses/nara/`; each holds a `note` (all synthetic), the record as `input`
and the expected `License`.

## Image lane (v0.3), also synthetic

| File | Stands for | Contents |
|---|---|---|
| `search_photographs.json` | `/records/search?q=…&typeOfMaterials=Photographs and other Graphic Materials&availableOnline=true&page=1&limit=10` | 8 records (NAIDs 100000101–100000108): unrestricted JPG + TIFF photo, `Restricted - Partly` with a `Copyright` restriction, `Unrestricted` with a `©` title, TIFF-only drawing, JPG on a non-allowlisted `http://` host, a moving-images record, a PDF-only record, an unrestricted GIF; `total.value` 512 |
| `details_100000101.json` | `/records/search?naId_is=100000101` | the first record of `search_photographs.json` |

Image URLs follow the swagger example `https://nara-media-001.s3.amazonaws.com/arcmedia/media/images/…`.
