# Sources

One page per source: terms of use, rate limits (with links), search and license mapping, renditions, and open verification items. `list_sources` shows which sources are enabled on your machine.

| id | Source | Default | Paging | Page size / deep-paging cap | Download hosts | Notes |
|---|---|---|---|---|---|---|
| `nasa` | [NASA Image and Video Library](nasa.md) | on | page | 100 / 10,000 | `images-assets.nasa.gov` | No duration or resolution in search. |
| `commons` | [Wikimedia Commons](commons.md) | on | offset | 50 / 10,000 | `upload.wikimedia.org` | Per-file licenses; duration and size known in search. |
| `internet_archive` | [Internet Archive](internet_archive.md) | on | page | 100 / 10,000 | `archive.org` and its subdomains | Prelinger, FedFlix, usgovfilms and nasa collections only. |
| `loc` | [Library of Congress](loc.md) | off | page | 100 / — | `tile.loc.gov`, `cdn.loc.gov` | Licenses are unknown in search; enable with `OPENFOOTAGE_ENABLED_SOURCES`. |

The license rules for every source are summarised in [licensing-model.md](../licensing-model.md#per-source-mapping).

## Verification items

Facts about the upstream APIs that were not confirmed when the source was first designed. Each source page records how its item was resolved.

| Source | Item | Status |
|---|---|---|
| `nasa` | Public page URL format `https://images.nasa.gov/details/{nasa_id}` | open, see [nasa.md](nasa.md) |
| `nasa` | Exact deep-paging cap (assumed 10,000) | open, see [nasa.md](nasa.md) |
| `nasa` | Current terms URL | open, see [nasa.md](nasa.md) |
| `commons` | Separator of multiple `Restrictions` values (assumed `\|`) | open, see [commons.md](commons.md) |
| `commons` | Video thumbnails through `iiurlwidth` | open, see [commons.md](commons.md) |
| `commons` | Deep-paging cap of `gsroffset` (assumed 10,000) | open, see [commons.md](commons.md) |
| `internet_archive` | Thumbnail service `https://archive.org/services/img/{id}` | open, see [internet_archive.md](internet_archive.md) |
| `internet_archive` | Set of video file formats offered as renditions | open, see [internet_archive.md](internet_archive.md) |
| `loc` | Documented burst and crawl rate limits | open, see [loc.md](loc.md) |
| `loc` | Media hosts and the shape of `resources[].files` | open, see [loc.md](loc.md) |
| `loc` | Largest page size | open, see [loc.md](loc.md) |

## Adding a source

See [adding-a-provider.md](../adding-a-provider.md). A new source adds its page here and a row to both tables.
