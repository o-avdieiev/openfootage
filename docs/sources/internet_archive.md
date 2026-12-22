# Internet Archive (`internet_archive`)

Status: implemented, enabled by default. Only four collections are ever queried: `prelinger`, `FedFlix`,
`usgovfilms` and `nasa` (`TRUSTED_COLLECTIONS`). Open upload collections such as `opensource_movies` are never queried,
and `get_clip_details` on an item outside these collections returns it with `unusable_reason` and an unknown license.

Media types: `video`, `image` (since v0.3). Still images come from the `nasa` collection **only**
(`TRUSTED_IMAGE_COLLECTIONS`); other image collections (`flickrcommons`, uploads) are uploader-asserted at best and
are never queried. An image item outside `nasa` (including the three film collections) is returned by
`get_clip_details` with `unusable_reason="not in an allowlisted Internet Archive image collection"` and an unknown
licence.

## Images (v0.3)

- Lane query: `<q> AND mediatype:image AND collection:(nasa)`, same escaping, title clause, fields (`mediatype`
  added to `fl[]`), sort and paging as the video lane. Verified live on 2026-12-19: 188,766 image items in the
  collection (5,499 for `apollo`); prefixes seen include `HSF-photo-*` (14,799 items), `GPN-*` (Great Images in
  NASA), `MSFC-*`, `C-*` (Glenn), `VE-*` (Visible Earth), `PLAN-PIA*` (Planetary Photojournal), `sts*`/`iss*`.
- Media type: a record's `mediatype` must match the lane (`movies` ↔ video, `image` ↔ image), otherwise the clip is
  unusable (`not an image (movies)`, `not a video (image)`). Details use the item's own `mediatype`; any other value
  (`texts`, `audio`) is unusable with no renditions. Identifiers are unique across media types, so ids are unchanged.
- Licence: the existing `nasa`-collection rules, unchanged: every creator NASA or federal → `us-gov-work`,
  `collection-default`; NASA with a partner or contractor credit (e.g. `NASA/JPL/Space Science Institute`) →
  `nasa-media-guidelines`; a creator that is not NASA (e.g. the Soviet photographer `I. Snegirev` on
  `GPN-2002-000167`) → the item's own fields (often none → unknown); an item's own restrictive rights always win.
- Renditions: files whose extension is an image container (`jpg`, `jpeg`, `png`, `gif`, `webp`, `avif`, `tif`,
  `tiff`, `svg`), excluding the `Item Tile` (`__ia_thumb.jpg`), the ~160 px `JPEG Thumb` derivative and `*.thumbs/`.
  `JPEG 2000` (`.jp2`) is not offered (not renderable). Typical items: one `JPEG` original (`HSF-photo-*`, `GPN-*`),
  or a `TIFF` original with a `JPEG` derivative (`sts110-361-004`: 17.6 MB TIFF, 1.1 MB JPEG). IA lists no image
  dimensions, so width/height are unknown and `best`/`smallest` go by bytes among web-renderable files (a TIFF only
  by name, or when nothing else exists).

## Terms of use

- Terms: <https://archive.org/about/terms.php>. The Internet Archive does not grant rights in the items it hosts;
  every license below is a claim made by the uploader or inferred by openfootage, never a guarantee.
- openfootage is not affiliated with or endorsed by the Internet Archive.

## Rate limits and politeness

The Internet Archive publishes no fixed request quota for its search and metadata APIs; it asks automated clients to
identify themselves and to keep request rates modest (<https://archive.org/help/aboutsearch.htm> points bulk users to
the Scraping API). openfootage therefore uses conservative settings:

| Setting | Value |
|---|---|
| `max_concurrency` | 2 |
| `min_interval_s` | 0.5 s between requests |
| `max_page_size` | 100 rows |
| `max_offset` | 10,000 (the documented deep-paging limit) |
| Calls per search window | at most 2 advancedsearch calls (an unaligned window spans two native pages); no per-item calls |

## Search mapping

- `GET https://archive.org/advancedsearch.php` with
  `q=(<escaped query>) AND mediatype:movies AND collection:(prelinger OR FedFlix OR usgovfilms OR nasa)`,
  `fl[]=identifier,title,description,creator,date,year,licenseurl,possible-copyright-status,rights,collection,runtime`
  and `sort[]=downloads desc,identifier asc`, `rows`, `page`, `output=json`. Comma-joined `fl[]` and `sort[]` values
  were verified live to behave like repeated parameters. The identifier tiebreak keeps the order stable across pages
  while download counts change.
- The user query is escaped for Lucene special characters (`+ - & | ! ( ) { } [ ] ^ " ~ * ? : \ /`) and bare `AND`,
  `OR`, `NOT` are lowercased, so `title:foo` is searched literally and users cannot add field queries. A blank query
  searches the collections only.
- A query of two or more words becomes `title:(<w1> OR <w2> …) AND (<escaped query>) AND …`: every word must occur
  somewhere (IA's default operator is AND) and at least one in the title. Relevance ordering cannot be used (IA
  rejects `sort[]=score`, and the default relevance order repeated items across pages in a live check on
  2026-12-19), and with the downloads sort alone "apollo moon landing" ranked *Experiments in the Revival of
  Organisms* first. With the title rule the top results were Apollo films (55 → 41 matches); single-word queries are
  unchanged.
- `native_count` is the number of returned docs. A doc without an identifier, or whose identifier does not match the
  clip id pattern, becomes an unusable placeholder clip (never dropped, so positions stay exact). The page is exhausted when it is short or reaches `numFound`.
- HTTP **507** or an `error` body containing `DEEP_PAGING` → exhausted page with a `DEEP_PAGING_LIMIT` warning. Any
  other `error` body (served with HTTP 200, e.g. `[BACKEND_ERROR] …` or a query syntax message) is never cached, is
  retried like a 503 and then raised as `UPSTREAM_ERROR`.
- Clip: `clip_id=identifier`; `title` (first value, else the identifier); `description` HTML-stripped and cut to 500
  characters; `creator` (lists joined with `; `, e-mail addresses dropped); `date[:10]`, else `year`;
  `duration_s` from `runtime` (`M:SS`, `H:MM:SS`, `1h 21' 03"`, `21' 49"`, plain seconds; anything else is unknown);
  `height` unknown in search; `page_url=https://archive.org/details/<id>`;
  `thumbnail_url=https://archive.org/services/img/<id>` (verified: HTTP 200 `image/jpeg`).

## License mapping

The item's own fields come first; all of them are uploader assertions (`uploader-asserted`):

1. `collection` minus user favourite lists (`fav-*`).
2. `licenseurl` → `from_cc_url`: `CC0-1.0` (basis `cc0`, including the malformed
   `licenses/publicdomain/zero/1.0/` variant), Public Domain Mark (`pd-mark`), the deprecated
   `licenses/publicdomain/` dedication (`CC-PDDC`, basis `pd-unspecified`), CC licenses (`cc-license`, ported URLs
   kept). An unrecognised URL falls through to the next step.
3. `possible-copyright-status`: `NOT_IN_COPYRIGHT` → `pd-unspecified`; rightsstatements `NoC-US` →
   `LicenseRef-openfootage-rs-noc-us` with a US-only jurisdiction note; any other rightsstatements value (`InC*`,
   `CNE`, `UND`, `NKC`) → unknown, whatever the free-text `rights` says.
4. `rights` that is just "Public Domain" (HTML stripped, case-insensitive, optional full stop) → `pd-unspecified`.
5. Otherwise unknown.

Collection rules then apply:

- **`FedFlix` / `usgovfilms`** hold state, university, commercial and broadcaster films as well as federal ones, so
  only positive government signals count (no blanket rule):
  - `org.c-span.*` identifiers → always `third_party_content` (C-SPAN programming is C-SPAN's copyright; the CC0
    `licenseurl` these items carry is not credible). Checked first.
  - Identifier prefix `gov.` or `govntis.` → US government work (`us-gov-work`, `collection-default`, which outranks
    a permissive uploader-asserted claim such as a malformed CC0 URL). Creators naming a partner or contractor on the
    shared credit list add `third_party_content`/`contractor_made`, which turns the claim into
    `LicenseRef-openfootage-gov-hosted`.
  - Creator matching an anchored pattern with a federal marker (`^United States\.`,
    `^(United States|U\.S\.) (Department|Dept\.?) of `, `^U\.S\. (Congress|House|Senate)\b`, `^National Archives\b`)
    or starting with a curated federal agency name (`FEDERAL_AGENCIES` in the module) → `us-gov-work`, `inferred`.
    **Every** creator must match; a creator string that names a second party after the agency
    (`NASA, Lockheed Martin`, `U.S. Army and Walt Disney`) or a listed partner/contractor does not.
    A bare `Department of …` (state, city or university) never matches.
  - Anything else → `third_party_content`, which makes commercial use unknown and caps confidence at `inferred`.
- **`nasa`**: when every creator contains the word `NASA` (or is federal) → `us-gov-work`, `collection-default`,
  plus the caveats `trademark_insignia`, `no_endorsement`, `publicity_likeness`. Creators naming a partner or
  contractor (`ESA / NASA`, `NASA/JPL-Caltech`, `Lockheed Martin for NASA`) are classified with the NASA provider's
  credit list and become `LicenseRef-openfootage-nasa-media-guidelines` (`agency-policy`, commercial use unknown,
  `inferred`). NASA next to an unlisted non-government creator → the item's own claim plus `third_party_content`.
  Items with no NASA creator keep the item's own claim.
- **Restrictive statements win.** None of the government rules above replace the item's own claim when it is
  restrictive: an NC or ND `licenseurl` is kept (so NC items are hidden as non-commercial), and a rightsstatements
  value other than NoC-US (`InC*`, `CNE`, `UND`, `NKC`) or a copyright notice in `rights` keeps the item unknown.
- **`prelinger`**: every item gets `music_rights` (soundtracks are the known risk), whatever its license. Prelinger
  items with no rights field stay unknown, so archival Prelinger films only appear with `include_unknown=true` or
  `commercial_only=false`. A collection-level statement, if adopted later, would map to `pd-unspecified` at `inferred`,
  never `collection-default`.
- `source_statement` is the `rights` and `possible-copyright-status` text.

### Counts behind the government rules (live, 2026-12-19)

| Query | Items |
|---|---|
| `collection:usgovfilms AND mediatype:movies` | 24,830 |
| … with `gov.*` identifiers | 7,367 (30%) |
| `collection:FedFlix` | 13,556 (5,591 `gov.*`, 92 `org.c-span*`) |
| usgovfilms outside FedFlix and not `gov.*` | 9,498 |
| `collection:prelinger AND mediatype:movies` | 10,584, of which only 1,914 have `licenseurl` |

The non-`gov.` usgovfilms items mix federal works (National Archives `111-…` reels, `mv_house_proceeding_*` by
"U.S. Congress", `govntis.*`) with non-federal ones (`edu.alaska.*`, industry and training films, `org.c-span.*`),
which is why a blanket downgrade was rejected.

### Classification of the recorded search fixture (`search_apollo.json`, 10 items)

| Rule | Items |
|---|---|
| `licenseurl` (CC-PDDC), Prelinger, `music_rights` | 3 |
| Prelinger without a rights field → unknown, `music_rights` | 1 |
| `nasa` + NASA creator → `us-gov-work`, `collection-default` | 3 |
| `gov.*` identifier → `us-gov-work`, `collection-default` | 1 |
| `nasa` with a non-NASA creator and no rights field → unknown | 2 |

The license goldens in `tests/fixtures/licenses/internet_archive/` cover every rule above, including the negative
creator cases.

## Details and renditions

- `GET https://archive.org/metadata/<id>`. An unknown identifier returns `{}` with HTTP 200 → `CLIP_NOT_FOUND`.
- Renditions are the files whose `format` is one of `h.264`, `h.264 HD`, `MPEG4`, `512Kb MPEG4`, `HiRes MPEG4`,
  `MPEG2`, `Ogg Video`, `Matroska`, `QuickTime`, `Cinepack`, `WebM`, excluding anything under a `*.thumbs/` directory.
  Formats seen live: `Cinepack` (`.avi`), `h.264`, `MPEG2`, `Ogg Video`, `512Kb MPEG4`, `HiRes MPEG4`; Real Media,
  MP3, GIF, thumbnails and metadata files are excluded.
- Rendition `id` = file name; `url=https://archive.org/download/<id>/<quoted name>`; `width`/`height`/`bytes` parsed
  from the metadata strings; `checksum="md5:<md5>"`. The clip's duration and frame size come from the largest file
  (`length`), falling back to `runtime`.
- `best` = the `source=original` file with the largest height (then size), falling back to the largest derivative;
  `smallest` = fewest bytes. A named rendition must be a video file listed in that item's metadata, so downloads always
  address an explicit item and file.
- Download URLs redirect (HTTP 302) to `https://dnNNNNNN.us.archive.org/0/items/<id>/<file>`; the download host
  allowlist is `archive.org`, whose dot-suffix match covers those hosts.

## Open verification items

- Verified on 2026-12-19: thumbnail URL, download redirect host, HTTP 507 deep-paging body, HTTP-200 error bodies,
  `{}` for unknown items, comma-joined `fl[]`/`sort[]`.
- `possible-copyright-status` could not be queried through advancedsearch (`possible-copyright-status:[* TO *]`
  returned 0 items), so its goldens are synthetic; the mapping follows the values observed in item metadata during
  design research.
- The video format set is confirmed for the formats listed above; `h.264 HD`, `MPEG4`, `Matroska`, `QuickTime` and
  `WebM` are kept from the IA format list but were not seen in the recorded items.
