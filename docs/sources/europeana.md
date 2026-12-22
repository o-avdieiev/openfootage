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

Video download hosts: `openbeelden.nl`, `filmportal.de` (both verified live serving MP4 over HTTPS). Image hosts:
see below. Add others only with a recorded fixture or a live probe.

## Images (v0.3)

Lanes: video and image; one lane per request. The image lane sends the same search with `qf=TYPE:IMAGE`
(`media=true&reusability=open&profile=minimal`; 2,570 open results for "lighthouse" on 2026-12-19).

- `media_type=image`, `duration_s=null`. Clip ids use the same `<dataset>~<local>` form; Europeana record ids never
  repeat across types, and `get_clip_details` takes the media type from the record's `type` (`IMAGE` or `VIDEO`).
- Search marks an image hit unusable when `edmIsShownBy[0]` is not on an allowlisted host (or is certainly not an image,
  such as `.pdf` or `.mp4`): `no direct media file on an allowed host`. Many image services have no file extension
  (`/internal/media/dispatcher/474908`, `?dimension=1200x1200`), so search accepts extensionless URLs on allowed hosts;
  details then need an `image/*` MIME type or an image extension.
- Records whose data provider is `Wikimedia Commons Community` are `duplicate of Commons` (the `commons` provider
  maps the same files from Commons' own per-item licence templates).
- Renditions: every `webResource` with MIME `image/jpeg|png|gif|webp|tiff` (or, without MIME, an image extension) on an
  allowlisted host; id `w<width>` (`original` when unknown; repeats `-2`, `-3`), width/height/bytes from the
  `ebucore*` fields. JPEG 2000 (`image/jp2`) is skipped (browsers cannot render it). The clip's width/height come from
  the largest rendition.
- Rights: identical to video, per item. NC/ND keep their flags (non-commercial / no derivatives), NoC-US and every
  other rightsstatements.org URI are unknown. Seen in image results: PDM, CC0, CC BY 4.0/3.0/2.5, CC BY-SA 4.0/3.0
  (ported 3.0/nl too).

### Image host allowlist

Tallied over 25 image queries × 100 results (2,500 open records, 2026-12-19); every host was probed with a real file
over HTTPS, following redirects. Exact hosts only:

| Host | Records | Note |
|---|---|---|
| `fotothek.slub-dresden.de` | 330 | links are `http://`; HTTPS verified (302 to a path on the same host) |
| `collections.smvk.se` | 281 | |
| `mm.dimu.org`, `ems.dimu.org` | 264 | DigitaltMuseum; serves JPEG bytes labelled `image/webp` (magic check decides) |
| `media.jhn.ngo` + `s3.eu-central-1.wasabisys.com` | 159 | National Library of Israel proxy redirects to that exact Wasabi host |
| `dryades.units.it` | 105 | links are `http://`; HTTPS verified |
| `collections.ajtte.com` | 88 | |
| `lh3.googleusercontent.com` | 56 | Rijksmuseum (exact host only) |
| `iiif.wellcomecollection.org`, `sammlungenonline.albertina.at` | 84 | |
| `upload.wikimedia.org` | 39 | Commons-community records are skipped anyway |
| `pub.raa.se`, `izw-medienarchiv.baw.de`, `iiif.universiteitleiden.nl`, `architekturmuseum.ub.tu-berlin.de`, `metadata.j-story.org` | 85 | |
| `samlingar.`/`carlotta.goteborgsstadsmuseum.se`, `lib.is` + `repository.teneo.libis.be`, `images.is.ed.ac.uk` + `digital.collections.ed.ac.uk` | 37 | each pair is a redirect chain |

Coverage: about 61 % of the sampled records (target was 70 %). The rest cannot be downloaded safely: `www.muis.ee`
(222, HTTP 403 to scripts), `blm.kulturhotell.se` (133) and `api.smk.dk` (timeouts), `eliaserver.elia.org.gr` (99, no
HTTPS), `www.esbirky.cz` (77) and `www.historypin.org` (53, HTTP 404), `mpfinlandrepox.zetcom.app` (67, HTTP 401),
numeric IP hosts and a long tail under 15 records each. They are counted as `filtered`.

## Open items

- The two multi-tenant hosts (`lh3.googleusercontent.com`, `s3.eu-central-1.wasabisys.com`) are allowed as exact hosts
  only; the licence-safety review should confirm that is acceptable.

- rightsstatements.org NoC-US is mapped to unknown here (unlike Internet Archive's `rs-noc-us`): Europeana's providers
  are European archives, and "no copyright in the United States" says nothing about use elsewhere.
- Links to YouTube, Vimeo or any other page that is not a direct file on an allowlisted host give
  `unusable_reason` "no direct file" (fixture `search_unusable.json`).

- Other EU archives that serve direct files through Europeana (for example `polimedia.upv.es`) are not allowlisted.
- Europeana's cursor-based paging (beyond 1,000 results) is not used.
