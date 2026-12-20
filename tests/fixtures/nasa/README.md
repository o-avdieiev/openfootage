# NASA Image and Video Library fixtures

Trimmed upstream responses used by the `nasa` provider tests. Third-party metadata in these files belongs to its
authors and is not covered by the project's license.

All requests went to `https://images-api.nasa.gov` (or the `images-assets.nasa.gov` location it returned) with the
project User-Agent, on 2026-12-19.

| File | Request | Trimming |
|---|---|---|
| `search_page1.json`, `search_page2.json` | `/search?q=apollo 11 launch&media_type=video&page=1` / `page=2`, `page_size=3` | none beyond the earlier capture |
| `search_by_id.json` | `/search?nasa_id=KSC_69-71212-sRGB&media_type=video` | none |
| `search_by_id_empty.json` | `/search?nasa_id=<unknown id>&media_type=video` | none |
| `asset.json` | `/asset/KSC_69-71212-sRGB` | none |
| `metadata.json` | the `metadata.json` of `KSC_69-71212-sRGB` | kept the `AVAIL:`, `QuickTime:Duration/ImageWidth/ImageHeight`, `File:` keys used |
| `search_perseverance.json` | `/search?q=perseverance rover&media_type=video&page=1&page_size=10` | dropped `keywords`, `album` and `rel=alternate` image links; descriptions over 300 characters keep their first 200 characters, ` … ` and the final credit line (or last 80 characters) |
| `search_credits.json` | five records picked from `q=webb telescope` and `q=artemis launch` (`page_size=100`) | assembled, not a single response; trimmed as above; `href` and `total_hits` rewritten |
| `search_empty.json` | `/search?q=zzqqxxnotathing&media_type=video&page=1&page_size=20` | none |
| `deep_paging_400.json` | body of the HTTP 400 for `/search?q=apollo&media_type=video&page=101&page_size=100` | none |
| `search_by_id_jpl.json` | `/search?nasa_id=JPL-20231227-M2020f-0001-Perseverance Rover Zooms in on Ancient Mars River&media_type=video` | trimmed as above |
| `asset_jpl.json` | `/asset/<same id>` | dropped the numbered `~small_N.jpg`, `~thumb_N.jpg`, `~medium_N.jpg`, `~large_N.jpg` images |
| `metadata_location_jpl.json` | `/metadata/<same id>` | none |
| `search_images.json` | `/search?q=apollo 11&media_type=image&page=1&page_size=5` | dropped `keywords` and `album`; descriptions trimmed as above |
| `search_by_id_image.json` | `/search?nasa_id=NHQ202409270001` | trimmed as above |
| `asset_image.json` | `/asset/NHQ202409270001` | none |
| `metadata_location_image.json` | `/metadata/NHQ202409270001` | none |
| `metadata_image.json` | the returned `metadata.json` location | kept the `AVAIL:NASAID/Center/MediaType/Title`, `File:FileSize/ImageWidth/ImageHeight/MIMEType`, `EXIF:Artist/Copyright`, `IPTC:CopyrightNotice/Credit`, `XMP:Credit/Rights/UsageTerms` and `ICC_Profile:ProfileCopyright` keys |
| `metadata_jpl.json` | the returned `metadata.json` location | kept the `AVAIL:NASAID/Center/Title`, `File:FileSize/MIMEType`, `QuickTime:Duration/ImageWidth/ImageHeight` keys |

License goldens for this source live in `tests/fixtures/licenses/nasa/`. Each holds a `note` (recorded record or
synthetic variant of one), the record as `input` and the expected `License`.
