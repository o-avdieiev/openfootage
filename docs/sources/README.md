# Sources

One page per source: terms of use, rate limits (with links), search and license mapping, renditions, and open verification items. `list_sources` shows which sources are enabled on your machine.

| id | Source | Default | Paging | Page size / deep-paging cap | Download hosts | Notes |
|---|---|---|---|---|---|---|
| `nasa` | [NASA Image and Video Library](nasa.md) | on | page | 100 / 10,000 | `images-assets.nasa.gov` | No duration or resolution in search; `get_clip_details` reads them from the asset metadata. |
| `commons` | [Wikimedia Commons](commons.md) | on | offset | 50 / 10,000 | `upload.wikimedia.org`, `thumb.wikimedia.org` | Per-file licenses; duration and size known in search. |
| `internet_archive` | [Internet Archive](internet_archive.md) | on | page | 100 / 10,000 | `archive.org` and its subdomains (downloads redirect to `dnNNN.us.archive.org`) | Prelinger, FedFlix, usgovfilms and nasa collections only; no resolution in search. |
| `loc` | [Library of Congress](loc.md) | off | page | 100 / 100,000 | `tile.loc.gov` | Licenses are unknown in search; 20 requests per minute. Enable with `OPENFOOTAGE_ENABLED_SOURCES`. |
| `pexels` | [Pexels](pexels.md) | on with `OPENFOOTAGE_PEXELS_API_KEY` | page | 80 / none documented | `videos.pexels.com`, `images.pexels.com` | Needs a free key (new key issuance paused as of 2026-12-19); built from the API docs, not yet verified live. |
| `pixabay` | [Pixabay](pixabay.md) | on with `OPENFOOTAGE_PIXABAY_API_KEY` | page | 200 / 500 | `cdn.pixabay.com`, `pixabay.com` (temporary image URLs) | Pixabay Content License for every upload; responses cached 24 h; 100 requests per minute. |
| `noaa_oer` | [NOAA Ocean Exploration video](noaa_oer.md) | on | offset | 100 / 10,000 | `ncei.noaa.gov`, `nodc.noaa.gov` (`data.nodc.noaa.gov` redirects to `www.ncei.noaa.gov`) | POST-only search; 360p MP4 downloads only (ProRes masters need a portal order). |
| `europeana` | [Europeana](europeana.md) | on with key (`OPENFOOTAGE_EUROPEANA_API_KEY`) | offset | 100 / 1,000 | video: `openbeelden.nl`, `filmportal.de`; images: the museum and library hosts [listed here](europeana.md#image-host-allowlist) | Per-item rights; records without a direct file on an allowed host are unusable. |
| `nara` | [US National Archives Catalog](nara.md) | on with `OPENFOOTAGE_NARA_API_KEY` | page | 100 / 10,000 | `nara-media-001.s3.amazonaws.com` | API key by email; 10,000 queries per month; nothing cached (NARA terms). Not verified live yet. |
| `dvids` | [DVIDS](dvids.md) | on with `OPENFOOTAGE_DVIDS_API_KEY` | page | 50 / 1,000 | `d34w7g4gy10iej.cloudfront.net` | US military and federal video and images; inferred US government work licence, downgraded by third-party credits. Past 1,000 results DVIDS silently repeats the last page, so the provider stops there. |
| `openverse` | [Openverse](openverse.md) | on with `OPENFOOTAGE_OPENVERSE_CLIENT_ID` and `OPENFOOTAGE_OPENVERSE_CLIENT_SECRET` | page | 20 / 240 | `live.staticflickr.com`, `d1lfxha3ugu3d4.cloudfront.net` | Images only; off without both credentials (anonymous access allows 10 searches a day); per-item CC licences, uploader-asserted except institutional sources. |
| `unsplash` | [Unsplash](unsplash.md) | on with `OPENFOOTAGE_UNSPLASH_API_KEY` | page | 30 / none documented | `images.unsplash.com` | Images only; Unsplash License with credit (Unsplash+ or no explicit free flag → unknown); every download triggers the tracking endpoint. Built from the API docs, not yet verified live. |
| `smithsonian` | [Smithsonian Open Access](smithsonian.md) | on with `OPENFOOTAGE_SMITHSONIAN_API_KEY` | offset | 100 / 10,000 (assumed) | `ids.si.edu` | Images only; CC0 items only (`media_usage:CC0` upstream; record and image must both be CC0); api.data.gov key, 1,000 requests per hour. |
| `aic` | [Art Institute of Chicago](aic.md) | on | page | 100 / 1,000 | `www.artic.edu` | Images only; public-domain works (CC0 images) only; IIIF up to 1686 px. Downloads send the `AIC-User-Agent` header the image server requires. |
| `cleveland` | [Cleveland Museum of Art](cleveland.md) | on | offset | 100 / none seen | `openaccess-cdn.clevelandart.org` | Images only; CC0 works only; print JPEG ~3400 px, TIFF masters by explicit id. |
| `wellcome` | [Wellcome Collection](wellcome.md) | on | page | 100 / 10,000 | `iiif.wellcomecollection.org` | Images only; per-image licence (PDM, CC0, CC BY; NC and in-copyright hidden); IIIF sizes from `info.json`. |
| `coverr` | [Coverr](coverr.md) | on with `OPENFOOTAGE_COVERR_API_KEY` | page | 50 (unverified) / none documented | `storage.coverr.co` | Video only; Coverr License; free API tier needs one credit link per post (in the description); premium, sponsored or unmarked items unknown. Built from the docs, not yet verified live. |

The license rules for every source are summarised in [licensing-model.md](../licensing-model.md#per-source-mapping).

## Verification items

Facts about the upstream APIs that were open when each source was designed, and how they were resolved against the live APIs (2026-12-19 unless stated). Each source page has the details.

| Source | Item | Status |
|---|---|---|
| `nasa` | Public page URL `https://images.nasa.gov/details/{nasa_id}` | verified: 200 for an id with spaces (single-page app, so the status alone does not prove the record renders). See [nasa.md](nasa.md). |
| `nasa` | Deep-paging cap | verified: 10,000 (`page * page_size` beyond it gives HTTP 400). The provider never requests past it and reports `deep_paging_limit`. |
| `nasa` | Details lookup by id | `nasa_id` search is prefix-matching upstream; the provider keeps only the record whose id is identical, else `clip_not_found`. |
| `nasa` | Asset URLs | the asset list carries raw spaces in hrefs; they are percent-encoded and upgraded to HTTPS. |
| `nasa` | Terms URL | verified (200). No published rate limit for `images-api.nasa.gov`. |
| `commons` | Separator of multiple `Restrictions` values | verified: `\|`. See [commons.md](commons.md). |
| `commons` | Video thumbnails through `iiurlwidth` | verified: JPEG on `thumb.wikimedia.org`; `utm_*` parameters are stripped. |
| `commons` | Deep-paging cap of `gsroffset` | verified: 10,000 (`gsroffset=10000` gives HTTP 200 with `cirrussearch-offset-too-large`). |
| `commons` | Load shedding | `cirrussearch-too-busy-error` arrives with HTTP 200; it is never cached and is retried like a 503. |
| `commons` | `{{PD-USGov-NASA}}` files | report `License: pd`, so they map to `pd-unspecified`, not `us-gov-work`. |
| `internet_archive` | Thumbnail service `https://archive.org/services/img/{id}` | verified (200 `image/jpeg`). See [internet_archive.md](internet_archive.md). |
| `internet_archive` | Deep paging | verified: HTTP 507 past 10,000 results → `deep_paging_limit` warning. |
| `internet_archive` | Error bodies | errors such as `[BACKEND_ERROR] …` arrive with HTTP 200; never cached, retried, then `upstream_error`. |
| `internet_archive` | Download host | verified: `archive.org/download/…` redirects (302) to `dnNNN.us.archive.org`, covered by the `archive.org` suffix. |
| `internet_archive` | Set of video file formats offered as renditions | confirmed for `Cinepack`, `h.264`, `MPEG2`, `Ogg Video`, `512Kb MPEG4`, `HiRes MPEG4`; the rest of the list was not seen live. |
| `loc` | Rate limits | verified from the loc.gov documentation: 20 requests per minute for the JSON API, blocked for 1 hour if exceeded. The provider waits 3 s between requests, one at a time. See [loc.md](loc.md). |
| `loc` | Media hosts and the shape of `resources[].files` | verified: files and thumbnails are on `tile.loc.gov` (the only allowlisted host); `files` is a list of lists on the item endpoint. |
| `loc` | Largest page size | 100 kept (responses offer 25/50/100/150; docs allow up to 1,000). |
| `loc` | Rights of Paper Print films | only a collection-level statement, not an item-level determination → unknown license, statement kept in `source_statement`. This is one reason `loc` is off by default. |
| `pexels` | API path, bad-key status and body, deep-paging cap, `size` on portrait videos, download hosts | open: built from the API docs, no live request yet (new key issuance paused). Fixtures are synthetic. See [pexels.md](pexels.md). |
| `pixabay` | Endpoint, `key` parameter, details by `id` | verified live. See [pixabay.md](pixabay.md). |
| `pixabay` | Download host, `totalHits` cap 500, `per_page` minimum 3, `q` maximum 100 characters | verified: every media URL on `cdn.pixabay.com`; out-of-range pages and limits give HTTP 400 text bodies. |
| `pixabay` | Bad key | verified: HTTP 400 `text/plain` `[ERROR 400] Invalid or missing API key`. |
| `pixabay` | `isAiGenerated` field | seen live, undocumented; noted in `source_statement`, no change to the flags. |
| `pixabay` | Bad key and unknown image, both HTTP 400 | verified; told apart by the text of the body. |
| `noaa_oer` | POST-only search, `meta.total`, deep-paging cap | verified: `offset + max` ≤ 10,000, past it HTTP 500 (never requested). See [noaa_oer.md](noaa_oer.md). |
| `noaa_oer` | Details of an unknown id; download host | verified: HTTP 500 with an `errors` body → `upstream_error`; `data.nodc.noaa.gov` 301 → `www.ncei.noaa.gov`. |
| `noaa_oer` | Partner collections and courtesy credits | rules implemented and covered by synthetic goldens; none seen in ~300 sampled granules. |
| `europeana` | Deep paging | verified: `start + rows - 1` ≤ 1,000, beyond it HTTP 400 → `deep_paging_limit`. See [europeana.md](europeana.md). |
| `europeana` | Direct-file hosts | verified: `openbeelden.nl` and `filmportal.de` serve MP4 over HTTPS; YouTube/Vimeo links and other hosts are unusable. Image hosts were probed one by one; `lh3.googleusercontent.com` is excluded and Wasabi is limited to one bucket (2026-12-21). |
| `europeana` | Rights URIs per record | search uses `rights`, details every `edmRights` and the file's `webResourceEdmRights`; the most restrictive wins. |
| `nara` | Response shape, record fields, video extensions, media host | open: from the swagger document only; fixtures are constructed. See [nara.md](nara.md). |
| `nara` | Bad-key and over-quota answers | partly verified: without a valid key the API path answers the HTML page with HTTP 200 (→ `api_key_rejected`); JSON 401/403/429 unverified. |
| `dvids` | Missing or malformed key | verified: HTTP 403 with `{"errors": [...]}` bodies. See [dvids.md](dvids.md). |
| `dvids` | Search `credit` shape, `files[].src` hosts, rights field in the asset JSON, `total_results` cap | open until checked with a key; both credit shapes handled; no rights field documented. |
| `dvids` | Deep paging past 1,000 | documented (DVIDS repeats the last page); the provider never requests it. |
| `openverse` | Registered-client limits, page size and depth; token error statuses; hosts beyond Flickr and Brooklyn Museum | open: recorded anonymously (3 requests); anonymous search limit 10/day and depth 240 verified from live headers. See [openverse.md](openverse.md). |
| `unsplash` | Rate-limit status (403), Unsplash+ flag names, deep paging, image host | open: built from the API docs, no live request (no key). Fixtures are synthetic. See [unsplash.md](unsplash.md). |
| `smithsonian` | Search shape, `media_usage:CC0` filter, `ids.si.edu` resources, content endpoint | verified with `DEMO_KEY` (2 requests). Open: invalid-key status, deep-paging window, page URL pattern, "Screen Image" format. See [smithsonian.md](smithsonian.md). |
| `aic` | Search, details, IIIF widths; `AIC-User-Agent` on downloads | verified: the image server answers 403 without the header and 200 with it (download verified 2026-12-21). See [aic.md](aic.md). |
| `cleveland` | Search filters, deep paging, image files | verified: `skip=41900` of 41,907 answers normally. See [cleveland.md](cleveland.md). |
| `wellcome` | Image search, licence ids, result cap, IIIF sizes | verified: `page * pageSize` ≤ 10,000, past it HTTP 400 → `deep_paging_limit`. See [wellcome.md](wellcome.md). |
| `coverr` | Flag names (`is_premium`, sponsored), page-size cap, watermarks on Demo keys, error bodies | open: built from the documentation, no live request (no key). Fixtures are synthetic. See [coverr.md](coverr.md). |

## Adding a source

See [adding-a-provider.md](../adding-a-provider.md). A new source adds its page here and a row to both tables, to the README's Sources table and to the per-source table of the licensing model (a test checks this).
