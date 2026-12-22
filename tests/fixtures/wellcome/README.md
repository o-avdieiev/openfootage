# Wellcome Collection fixtures

Recorded on 2026-12-19 from `https://api.wellcomecollection.org/catalogue/v2/images` and
`https://iiif.wellcomecollection.org` without a key, with the project's generic User-Agent. Trimmed: the
`thumbnail` location (a copy of the first location) and `averageColor` removed from images; `info.json` keeps
`@context`, `@id`, `protocol`, `width`, `height`, `sizes`.

| File | Request | Notes |
|---|---|---|
| `search_page.json` | `GET /images?query=hogarth&page=1&pageSize=10&include=source.contributors` | 10 images (pdm and cc-by), total 320 |
| `image_avd5pgjb.json` | `GET /images/avd5pgjb?include=source.contributors` | pdm, IIIF `L0011861` |
| `image_ts7gybyc.json` | `GET /images/ts7gybyc?include=source.contributors` | cc-by (licence URL on `http://`) |
| `image_cbdf9m75.json` | `GET /images/cbdf9m75?include=source.contributors` | cc-by-nc, credit Royal Veterinary College |
| `image_guvv7htb.json` | `GET /images/guvv7htb?include=source.contributors` | pdm on an IIIF image and an IIIF presentation location |
| `image_hwjyh7rg.json` | `GET /images/hwjyh7rg?include=source.contributors` | `inc` (in copyright) with open access |
| `info_L0011861.json` | `GET https://iiif.wellcomecollection.org/image/L0011861/info.json` | 1182×1674 |
| `search_empty.json` | `GET /images?query=zzqqxxnotathingqq&page=1&pageSize=10` | |
| `error_deep_paging.json` | `GET /images?query=anatomy&page=101&pageSize=100` | HTTP 400 past 10,000 |
| `error_page_size.json` | `GET /images?query=anatomy&page=1&pageSize=200` | HTTP 400 |
| `error_not_found.json` | `GET /images/zzzzzzzz` | HTTP 404 |

License goldens live in `tests/fixtures/licenses/wellcome/` (five recorded, three synthetic variants).
