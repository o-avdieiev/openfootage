# Europeana (`europeana`)

Status: implemented, on by default **when `OPENFOOTAGE_EUROPEANA_API_KEY` is set**; without it the source is
disabled with `missing API key: set OPENFOOTAGE_EUROPEANA_API_KEY`.

Europeana aggregates European archives. For video it mainly serves **Openbeelden** (Netherlands Institute for Sound &
Vision: Polygoon newsreels and more, CC BY-SA / Public Domain Mark, direct MP4/OGV on `www.openbeelden.nl`) and
**filmportal.de** (German Federal Archives, direct MP4 on `www.filmportal.de`). Openbeelden's own OAI-PMH endpoint has
no keyword search, so Europeana is the way in.

## API key and terms

- Request a free personal key with the form at <https://pro.europeana.eu/pages/get-api> (sent by email). Set it as
  `OPENFOOTAGE_EUROPEANA_API_KEY` in the MCP client's `env` block; never commit it.
- Europeana's public demo key is for trying the API by hand only; openfootage never uses it as a default.
- API terms of use: <https://pro.europeana.eu/page/api-terms-of-use> (Europeana pages answer 403 to scripts; confirm
  the URL in a browser).
- The key is sent as the `wskey` query parameter, which openfootage redacts from logs, errors and cache keys.
  Europeana echoes the key in responses (`apikey`, `link`, the `utm_campaign` of `guid`); the provider never reads
  those fields.

## Rate limits and politeness

No published rate limit (fair use). Provider settings: `max_concurrency=2`, `min_interval_s=0.2`, `max_page_size=100`,
`max_offset=1000`.

## Search mapping

- `GET https://api.europeana.eu/record/v2/search.json?wskey=<key>&query=<query>&qf=TYPE:VIDEO&media=true&reusability=open&profile=minimal&start=<offset+1>&rows=<n>`
  (`start` is 1-based; an empty query becomes `*`).
- Deep paging (verified live 2026-12-19): `start + rows - 1` may not exceed 1,000; beyond it HTTP 400 with
  `code: 400-SL`. The provider shrinks the last window to end at 1,000, never requests past it, and reports
  `deep_paging_limit` (also if the 400-SL error arrives anyway).
- `success: false` bodies are never cached; a bad key answers HTTP 401 `401_key_invalid` → `api_key_rejected`.
- `clip_id`: the Europeana id `/2051906/data_euscreenXL_…` without the leading `/`, with the inner `/` replaced by `~`
  (`2051906~data_euscreenXL_…`); pattern `[0-9A-Za-z_]{1,64}~[0-9A-Za-z_.-]{1,200}`. Details map it back.
- Title: the English `dcTitleLangAware` value, else `title[0]` (note: some English titles are machine translations).
  `page_url`: `https://www.europeana.eu/item/<dataset>/<local>` (built from the id, never from the tracked `guid`).
  `thumbnail_url`: `edmPreview[0]`. `creator`: `dataProvider[0]`. `date`: `year[0]`.
- Usable only when `edmIsShownBy[0]` is a video file (`.mp4`, `.ogv`, `.webm`, `.mov`, `.mpg`, …) on an allowlisted
  host (`http://` is upgraded to `https://` only for those hosts). YouTube/Vimeo links and landing pages give
  `unusable_reason="no direct media file on an allowed host"`. In a 100-result sample for "train", 85 of 100 were
  direct files on `www.openbeelden.nl` or `www.filmportal.de`.

## License mapping

Per item, from `rights[0]` in search and from every aggregation's `edmRights` plus the media file's
`webResourceEdmRights` in details (confidence `explicit-per-item`):

| Rights URI | License | Commercial use |
|---|---|---|
| `creativecommons.org/publicdomain/zero/1.0/` | `CC0-1.0` (basis `cc0`) | yes |
| `creativecommons.org/publicdomain/mark/1.0/` | `LicenseRef-openfootage-pd-mark` (basis `pd-mark`) | yes |
| `creativecommons.org/licenses/by/…`, `by-sa/…` | `CC-BY-*`, `CC-BY-SA-*` | yes (attribution; share-alike) |
| `creativecommons.org/licenses/by-nc*/…`, `by-nd/…` | the matching CC id | NC: no; ND: no derivatives |
| `rightsstatements.org/vocab/*` (InC, NoC-NC, NoC-US, CNE, …), anything else | unknown | unknown |

Restrictive evidence always wins: if a record carries several different rights URIs, an NC or ND licence among them
is used as is (the most restrictive one, even next to an unrecognised URI, because `commercial_use=false` is stronger
evidence than unknown); otherwise any unrecognised URI makes the license unknown, else the most restrictive one is
used. `source_statement` lists them all. Attribution uses
TASL with the first (English) `dcCreator`, else the data provider. Search uses `reusability=open`, so most hits are
CC0, PDM, CC BY or CC BY-SA.

## Renditions

`get_clip_details` reads `GET https://api.europeana.eu/record/v2/<dataset>/<local>.json?wskey=<key>` and merges the
`webResources` of all aggregations per URL. Each `video/*` resource (or a resource with a video file extension and no
MIME type) on an allowlisted host is a rendition: id `<height>p` (`original` when the height is unknown; repeats get
`-2`, `-3`), width/height/bytes from `ebucoreWidth`/`ebucoreHeight`/`ebucoreFileByteSize`, and the clip duration from
`ebucoreDuration` (milliseconds). Usually one file per record; Openbeelden files are often small (352x288).

Download hosts: `openbeelden.nl`, `filmportal.de` (both verified live serving MP4 over HTTPS). Add others only with a
recorded fixture.

## Open items

- rightsstatements.org NoC-US is mapped to unknown here (unlike Internet Archive's `rs-noc-us`): Europeana's providers
  are European archives, and "no copyright in the United States" says nothing about use elsewhere.
- Links to YouTube, Vimeo or any other page that is not a direct file on an allowlisted host give
  `unusable_reason` "no direct file" (fixture `search_unusable.json`).

- Other EU archives that serve direct files through Europeana (for example `polimedia.upv.es`) are not allowlisted.
- Europeana's cursor-based paging (beyond 1,000 results) is not used.
