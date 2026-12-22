# Wellcome Collection (`wellcome`)

Status: implemented (v0.3), still images only, keyless, enabled by default.

## Terms of use

- Catalogue API: <https://developers.wellcomecollection.org/> (the `terms_url`); images via the IIIF Image API on
  `iiif.wellcomecollection.org`. Each image states its own licence; CC BY images need a credit (the attribution
  text carries it).
- No key and no documented rate limit. One request at a time, 0.5 s apart.

## Search mapping

- `GET https://api.wellcomecollection.org/catalogue/v2/images?query=<query>&page=<n>&pageSize=<size>&include=source.contributors`
  (offset windows through at most two pages). With `commercial_only` the provider adds
  `locations.license=pdm,cc-0,cc-by` (`ServerFilter.LICENSE`); the service filters again anyway.
- `pageSize` 1–100 (HTTP 400 otherwise). "Only the first 10000 images are available in the API" (HTTP 400 past it,
  verified): `max_offset` is 10,000; the provider never requests past it and maps that 400 to `deep_paging_limit`.
- Clip: `clip_id` = image `id`; `title` = `source.title`; `creator` = the primary contributor's label, else the
  location's `credit`; `page_url` = `https://wellcomecollection.org/works/<source.id>/images?id=<id>`;
  `thumbnail_url` = IIIF 400 px. Search has no pixel size (only `aspectRatio`), so `width`/`height` are null there.
- The image service is the first `iiif-image` location whose URL is `https://iiif.wellcomecollection.org/image/<id>/info.json`.
  No such location → `unusable_reason = "no IIIF image"`. Any access condition whose status is not `open`, or none
  at all → `access not open (…)`.

## License mapping

Every location (image service and IIIF presentation) is mapped; they must agree.

| `license.id` | Result |
|---|---|
| `pdm` | Public Domain Mark (`pd-mark`), `explicit-per-item` |
| `cc-0` | `CC0-1.0`, `explicit-per-item` |
| `cc-by`, `cc-by-sa`, `cc-by-nd`, `cc-by-nc`, `cc-by-nc-sa`, `cc-by-nc-nd` | the CC licence from `license.url` (version from the URL), only when the URL names the same licence; NC/ND are hidden by `commercial_only` |
| `inc`, `ogl`, `opl`, anything else; or an id/URL mismatch | unknown |
| locations with different licences | unknown ("conflicting licences") |
| a location that cannot be read | unknown |

Goldens: `tests/fixtures/licenses/wellcome/`. `inc` (in copyright) images are served with open access, so they are
searchable but always unknown.

## Renditions

Details also read `<service>/info.json` (one extra request) for the full size. Renditions: `max`
(`/full/max/0/default.jpg`) and `w843`/`w1920` (`/full/<w>,/0/default.jpg`) when the image is wider. Host:
`iiif.wellcomecollection.org`. Restricted or unusable images have no renditions.
