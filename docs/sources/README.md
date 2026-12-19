# Sources

One page per source: terms of use, rate limits (with links), search and license mapping, renditions, and open verification items. `list_sources` shows which sources are enabled on your machine.

| id | Source | Default | Paging | Page size / deep-paging cap | Download hosts | Notes |
|---|---|---|---|---|---|---|
| `nasa` | [NASA Image and Video Library](nasa.md) | on | page | 100 / 10,000 | `images-assets.nasa.gov` | No duration or resolution in search; `get_clip_details` reads them from the asset metadata. |
| `commons` | [Wikimedia Commons](commons.md) | on | offset | 50 / 10,000 | `upload.wikimedia.org` | Per-file licenses; duration and size known in search. |
| `internet_archive` | [Internet Archive](internet_archive.md) | on | page | 100 / 10,000 | `archive.org` and its subdomains (downloads redirect to `dnNNN.us.archive.org`) | Prelinger, FedFlix, usgovfilms and nasa collections only; no resolution in search. |
| `loc` | [Library of Congress](loc.md) | off | page | 100 / 100,000 | `tile.loc.gov` | Licenses are unknown in search; 20 requests per minute. Enable with `OPENFOOTAGE_ENABLED_SOURCES`. |
| `pexels` | [Pexels](pexels.md) | on with `OPENFOOTAGE_PEXELS_API_KEY` | page | 80 / none documented | `videos.pexels.com` | Needs a free key (new key issuance paused as of 2026-12-19); built from the API docs, not yet verified live. |
| `pixabay` | [Pixabay](pixabay.md) | on with `OPENFOOTAGE_PIXABAY_API_KEY` | page | 200 / 500 | `cdn.pixabay.com` | Pixabay Content License for every upload; responses cached 24 h; 100 requests per minute. |
| `noaa_oer` | [NOAA Ocean Exploration video](noaa_oer.md) | on | offset | 100 / 10,000 | `ncei.noaa.gov`, `nodc.noaa.gov` (`data.nodc.noaa.gov` redirects to `www.ncei.noaa.gov`) | POST-only search; 360p MP4 downloads only (ProRes masters need a portal order). |
| `europeana` | [Europeana](europeana.md) | on with key (`OPENFOOTAGE_EUROPEANA_API_KEY`) | offset | 100 / 1,000 | `openbeelden.nl`, `filmportal.de` | Openbeelden and filmportal.de; per-item rights; records without a direct file are unusable. |
| `nara` | [US National Archives Catalog](nara.md) | on with `OPENFOOTAGE_NARA_API_KEY` | page | 100 / 10,000 | `nara-media-001.s3.amazonaws.com` | API key by email; 10,000 queries per month; nothing cached (NARA terms). Not verified live yet. |
| `dvids` | [DVIDS](dvids.md) | on with `OPENFOOTAGE_DVIDS_API_KEY` | page | 50 / 1,000 | `d34w7g4gy10iej.cloudfront.net` | US military and federal video; inferred US government work licence, downgraded by third-party credits. Past 1,000 results DVIDS silently repeats the last page, so the provider stops there. |

The license rules for every source are summarised in [licensing-model.md](../licensing-model.md#per-source-mapping).

## Verification items

Facts about the upstream APIs that were open when each source was designed, and how they were resolved against the live APIs on 2026-12-19. Each source page has the details.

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

## Adding a source

See [adding-a-provider.md](../adding-a-provider.md). A new source adds its page here and a row to both tables.
