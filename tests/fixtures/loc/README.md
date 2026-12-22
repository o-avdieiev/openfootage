# Library of Congress fixtures

Trimmed upstream responses used by the `loc` provider tests. Third-party metadata in these files belongs to its
authors and is not covered by the project's license.

Recorded 2026-12-19 from the loc.gov JSON API with a descriptive User-Agent. Trimming: search results keep `id`,
`title`, `date`, `contributor`, `description` (first entry, 200 chars), `online_format`, `original_format`,
`image_url`, `url`, `access_restricted` and `resources` (`caption`, `download_restricted`, `duration`, `height`,
`width`, `image`, `url`, `video`, `files`); `pagination` keeps `current`, `next`, `of`, `perpage`, `total`. Item
responses keep `item` (`id`, `title`, `date`, `contributor_names`, `summary`, `rights`, `rights_advisory`,
`access_restricted`, `url`, `image_url`) and `resources` unchanged.

| File | Request | Notes |
|---|---|---|
| `search_edison_train.json` | `GET /film-and-videos/?q=edison%20train&fo=json&c=5&sp=1&at=results,pagination` | Five Paper Print films. |
| `search_apollo_page2.json` | `GET /film-and-videos/?q=apollo&fo=json&c=25&sp=2&at=results,pagination` | Results 1, 2, 7, 14, 15, 16 of the page; `afc2001001.00060` is audio-only. |
| `search_empty.json` | `GET /film-and-videos/?q=qxzvbnmwplk&fo=json&c=5&sp=1&at=results,pagination` | No results. |
| `item_00694211.json` | `GET /item/00694211/?fo=json&at=item,resources` | "Freight train" (1898); collection-wide rights statement; `.mp4` and `.mov` files. |
| `item_2021689967.json` | `GET /item/2021689967/?fo=json&at=item,resources` | Event webcast; copyrighted-materials statement; `download_restricted: true`. |
| `error_503.json` | same item request, first attempt | Body served with HTTP 503 (only `status` and `exception` kept). |
| `search_photos_dust_bowl.json` | `GET /photos/?q=dust%20bowl&fo=json&fa=online-format:image&c=6&sp=1&at=results,pagination` | Image lane, recorded 2026-12-19: five American Folklife Center card images (IIIF) and one FSA photo (`storage-services` files). |
| `item_2017759848.json` | `GET /item/2017759848/?fo=json&at=item,resources` | FSA/OWI photo "Kansas \"dust bowl\" farmer" (1936); `rights_advisory` "No known restrictions. For information, see …"; JPEG/GIF derivatives and two TIFF masters (width/height 0). Item also keeps `online_format`/`original_format`. |
| `item_afc9999005.10348.json` | `GET /item/afc9999005.10348/?fo=json&at=item,resources` | Card catalog image; "No known restrictions on use or reproduction."; IIIF `pct:100`/`pct:50` JPEGs and a JPEG 2000 master with `info.json`. |
| `item_no_known_restrictions.json` | **synthetic** | `item_00694211.json` with `rights` and `rights_advisory` replaced by the "No known restrictions on publication" phrase used on other loc.gov records. |
