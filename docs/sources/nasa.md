# NASA Image and Video Library (`nasa`)

Status: implemented (v0.1); still images since v0.3. Enabled by default. No API key. Media types: `video`, `image`.

## Terms of use

- Media guidelines: <https://www.nasa.gov/nasa-brand-center/images-and-media/> (the `terms_url`; checked 2026-12-19).
  Each asset's `metadata.json` points to the older address `http://www.nasa.gov/multimedia/guidelines/index.html`,
  which now redirects there.
- NASA material is generally not subject to copyright in the United States. The NASA insignia, logotype and seal
  are protected; NASA may not be presented as endorsing a product; identifiable people need their own release.
  Every clip therefore carries the caveats `trademark_insignia`, `no_endorsement` and `publicity_likeness`.
- Material credited to partner agencies, contractors, universities or wire services may be copyrighted by them.

## Rate limits and politeness

- `images-api.nasa.gov` takes no API key and publishes no rate limit (the `api.nasa.gov` key limits do not apply to
  it). openfootage keeps at most 2 concurrent requests and identifies itself with its User-Agent.
- Deep paging: verified live on 2026-12-19, a request whose `page * page_size` is at most 10,000 answers 200
  (`page=100&page_size=100`, `page=10000&page_size=1`); beyond that it answers HTTP 400
  `{"reason": "Maximum number of search results have been displayed. Please refine your search."}`.
  `max_offset` is 10,000. The provider does not send requests past the cap and reports `deep_paging_limit`;
  a 400 with `reason` on a later page is reported the same way, while a 400 on page 1 is an upstream error.

## Search mapping

- `GET https://images-api.nasa.gov/search?q=<query>&media_type=<video|image>&page=<n>&page_size=<size>` (page size
  ≤ 100; one request per lane), served as an offset window through at most two native pages. The image lane was
  verified live on 2026-12-19 (`q=apollo 11&media_type=image`: 1,522 hits); the deep-paging cap is the same.
- A page is exhausted when it has fewer items than `page_size` or no `rel=next` link. `total` = `metadata.total_hits`.
- A body without a `collection` object is treated as an error, retried and never cached.
- Clip: `clip_id` = `nasa_id` (may contain spaces and punctuation such as `’` and `@`; `/ \ ? # %` and control
  characters are rejected), `title` (falls back to the id), `description` (HTML stripped, at most 500 characters), `creator` = `secondary_creator` or
  `photographer` or `NASA` (`n/a` counts as empty), `date` = `date_created[:10]`, `thumbnail_url` = the
  `rel=preview` link (HTTPS, path percent-encoded), `page_url` = `https://images.nasa.gov/details/<url-encoded id>`.
- NASA search has no duration or resolution, so `duration_s` and `height` are unknown in search results and
  duration/height filters cannot be verified for NASA hits. For the same reason a NASA clip and its Internet Archive
  mirror are rarely deduplicated (deduplication needs a duration).
- Records with an unsafe or missing `nasa_id` become unusable placeholder clips (never dropped); a record whose
  `media_type` is not the lane's (`not a video (image)`, `not an image (video)`, `audio`) becomes a clip with
  `unusable_reason`.
- Images: `media_type=image`, `duration_s=null`; `width`/`height` come from the `rel=canonical` link (the `~orig`
  file), which most records carry (older GSFC archive records omit them: unknown). `nasa_id` values are unique across
  media types, so image ids need no prefix.

## License mapping

- Default: id `LicenseRef-openfootage-us-gov-pd`, basis `us-gov-work`, confidence `source-default`,
  `jurisdiction_note` = the US government work note.
- `center == "JPL"`: caveat `contractor_made` (JPL is operated by Caltech).
- Credits are read from the last `Credit:` / `Image credit:` / `Video credit:` line of the description, every
  `courtesy (of) …` segment, plus `secondary_creator` and `photographer`, split on `/ , ; &` and the words `and`/`for`
  (`licenses.credit_caveats`, shared with the Internet Archive `nasa` collection):
  - tokens naming an organisation in the curated `NON_GOV_ORGS` list (`licenses.py`; ESA, JAXA, CSA, Roscosmos,
    ISRO, DLR, CNES, SpaceX, Boeing, Lockheed Martin, Northrop Grumman, Blue Origin, Sierra Space, Axiom, ULA /
    United Launch Alliance, STScI, Rocket Lab, Firefly, Intuitive Machines, Astrobotic, Bigelow, Virgin Galactic,
    Ball Aerospace, ASU, MSSS, SwRI, APL, JHUAPL, University, Getty, AP, Associated Press, Reuters, AFP; whole word,
    any case) add `third_party_content`;
  - tokens naming JPL, JPL-Caltech, Caltech or Jet Propulsion Laboratory add `contractor_made`;
  - every other token (NASA, centre codes, personal names such as `NASA/Bill Ingalls`) counts as NASA.
  The list is curated because staff are credited by personal name; an open-ended rule would flag them all.
- A copyright notice (`©`, `(c) <year>`, "copyright" not negated as in "not protected by copyright") in the
  description or in any metadata rights field (`XMP:Rights`, `EXIF:Copyright`, `IPTC:CopyrightNotice`,
  `AVAIL:Copyright`; never `ICC_Profile:ProfileCopyright`, which is the colour profile's) adds `third_party_content`.
- Rights fields are `XMP:Rights`, `EXIF:Copyright`, `IPTC:CopyrightNotice`, `AVAIL:Copyright`, `XMP:UsageTerms`,
  `XMP:Instructions` and `IPTC:SpecialInstructions`. A list counts element by element; any other non-string value is
  unrecognised. `Released to Public` and `MANDATORY CREDIT: (NASA/…)` were seen live (`NHQ202202070002`).
- Each metadata rights field is read **in full** and must be recognised, otherwise it adds `third_party_content`.
  Neutral values are:
  - NASA's own pointer `For copyright and restrictions refer to <URL>` where the URL is exactly
    `nasa.gov/multimedia/guidelines[/index.html]` or `nasa.gov/nasa-brand-center/images-and-media/` (present in most
    photos, verified live on `NHQ202409270001`). Text joined to the URL, another path or another host is not the pointer;
  - a NASA credit in which every party is NASA, a NASA centre, JPL (which adds `contractor_made`) or a staff member's
    name next to NASA (`NASA/Keegan Barber`); a name on its own is not enough;
  - `public domain`, `released to public`, `no copyright`, `not copyrighted`, `none`, `n/a`.
  A photo's field may combine the pointer with a NASA credit. A **video's** may not: any text besides the pointer
  downgrades it, as in v0.2.
- `all rights reserved`, `not for commercial use`, `permission required`, `used with permission` and `editorial use` in
  the description or a metadata credit add `third_party_content`.
- Metadata credits (`XMP:Credit`, `IPTC:Credit`) and rights fields are added to the credits above, and a non-empty
  `AVAIL:UseRestrictions` other than `none` adds `third_party_content` (details only).
- `third_party_content` or `contractor_made` switches the id to `LicenseRef-openfootage-nasa-media-guidelines`
  (basis `agency-policy`, `attribution_required=true`, commercial use and derivatives unknown, confidence capped at
  `inferred`) with a note that the work may not be a US government work. The credit line never says "public domain"
  for these items.
- Attribution author = the credit line up to the first HTML tag or paragraph gap (HTML entities unescaped; GSFC
  image descriptions are one-line HTML), else (for downgraded items) the creator field naming the third party, else
  `NASA`. Third parties are still looked for in the whole credit segment.
- `source_statement` = the first rights field that is not neutral, else the first non-empty one (plus `Use restrictions: …`), in details only.
- Downgrade rate over the recorded search fixtures: 9 of 21 records (8 JPL records, 1 crediting Northrop Grumman).
  The fixtures lean towards Mars missions, so treat this as an upper-range example, not a library-wide figure.

## Details and renditions

- `GET /search?nasa_id=<id>` for the record (no `media_type` filter: the record's own type makes the clip a video or
  an image). Upstream matching is not exact (a prefix of an id
  also matches), so only the record with the identical `nasa_id` is used; none → `clip_not_found`.
- `GET /asset/<url-encoded id>` lists files; 404 → `clip_not_found`. Renditions are the `.mp4`/`.mov` files with
  the suffix `~orig`, `~large`, `~medium`, `~small`, `~mobile` or `~preview` (id = the suffix without `~`).
  Captions (`.srt`, `.vtt`), images (`.jpg`) and `metadata.json` are ignored, duplicates (the list repeats
  `~orig.mp4`) are dropped, `http://` is upgraded to `https://` and the path is percent-encoded (hrefs carry raw
  spaces). Only `images-assets.nasa.gov` URLs are kept.
- `GET /metadata/<url-encoded id>` returns `{"location": ...}`; the location (on `images-assets.nasa.gov` only) is
  fetched for `QuickTime:Duration` (`H:MM:SS` or `12.5 s`) → `duration_s`, `QuickTime:ImageWidth/ImageHeight`
  (integers or digit strings) → clip and `orig` size, `File:FileSize` (`54 MB`, `1632 MiB`) → `orig` bytes.
  Any metadata failure still returns details, with those fields unknown. The rights fields were then not checked, so
  the confidence is `inferred` instead of `source-default` and `source_statement` says so. Search results never read
  the metadata file; call details before relying on a licence.
- `best` = `orig`; `smallest` = `mobile`, else `preview`, else `small`, else the generic choice.
- Images: renditions are the `~orig`, `~large`, `~medium`, `~small` files (`.jpg`, `.png`, `.gif`, `.webp`, `.tif`);
  `~thumb` (the search preview) is not offered. Width, height and bytes come from the record's links (`large`
  1920 px, `medium` 1280 px, `small` 640 px wide for landscape photos); the `orig` falls back to `File:ImageWidth` /
  `File:ImageHeight` / `File:FileSize` from `metadata.json` (verified live), which also set the clip's frame size.
  `best` = the largest web-renderable rendition (a TIFF `orig` only by explicit id), `smallest` = the fewest bytes.

## Open verification items

- Page URL `https://images.nasa.gov/details/<id>`: answers 200 for an id with spaces (the site is a single-page app,
  so the status alone does not prove the record renders).
- Deep-paging cap: verified (10,000).
- Terms URL: verified (200).
- No published rate limit found for `images-api.nasa.gov`.
