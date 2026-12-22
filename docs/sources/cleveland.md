# Cleveland Museum of Art (`cleveland`)

Status: implemented (v0.3), still images only, keyless, enabled by default.

## Terms of use

- Open Access API: <https://openaccess-api.clevelandart.org/> (the `terms_url`); Open Access programme:
  <https://www.clevelandart.org/open-access>. Works marked CC0 can be used for any purpose; other works keep their
  rights.
- No key and no documented rate limit. The provider sends one request at a time, 0.5 s apart.

## Search mapping

- `GET https://openaccess-api.clevelandart.org/api/artworks/?q=<query>&cc0=1&has_image=1&limit=<size>&skip=<offset>&fields=id,accession_number,title,url,images,share_license_status,copyright,creditline,creators,creation_date,type`.
  `cc0=1` is always sent (`ServerFilter.LICENSE`); `fields` keeps responses small.
- Page size ≤ 100. No deep-paging cap seen: `skip=41900` of 41,907 answered normally (2026-12-19), so `max_offset`
  is `None`. A page is exhausted when short or when `skip + count ≥ info.total`.
- Clip: `clip_id` = `id`; `title`; `creator` = the first creator's `name` (else `description`); `date` =
  `creation_date`; `width`/`height` of the `print` image (else `web`); `thumbnail_url` = the `web` image;
  `page_url` = `url` when it is on `https://clevelandart.org/art/`, else built from the id.
- Image sizes arrive as strings (`"900"`) and are parsed. A record without a usable web or print image is a clip
  with `unusable_reason = "no image"`.

## License mapping

| Evidence | Result |
|---|---|
| `share_license_status == "CC0"` and empty `copyright` | `CC0-1.0`, basis `cc0`, `explicit-per-item`; `creditline` as `source_statement` |
| anything else (`"Copyrighted"`, missing, or a copyright statement) | unknown; the statement is the `source_statement` |

Goldens: `tests/fixtures/licenses/cleveland/`.

## Renditions

On `openaccess-cdn.clevelandart.org`: `web` (~900 px JPEG), `print` (~3400 px JPEG) and `full` (TIFF master, up to
~14,500 px; explicit rendition id only, since `best`/`smallest` choose web-renderable images). Width, height and
bytes come from the record.

## Open items

- Cleveland marks some works by artists who died less than 70 years ago as CC0 (for example Picasso prints, which
  may be public domain in the US by publication date). The provider follows the museum's per-item CC0 statement;
  check the status in your own jurisdiction for such works.
