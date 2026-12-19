# Wikimedia Commons (`commons`)

Status: implemented, enabled by default.

## Terms of use

Files on Commons carry their own license, chosen by the uploader and reviewed by the community. Reuse outside
Wikimedia must follow that license: see
[Commons:Reusing content outside Wikimedia](https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia).
API access follows the [Wikimedia API etiquette](https://www.mediawiki.org/wiki/API:Etiquette) and the
[User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy): every request
carries a descriptive `User-Agent` (`openfootage/<version> (+<project URL>)`, plus `OPENFOOTAGE_CONTACT` if set).

## Rate limits and politeness

The API etiquette asks clients to make requests in series rather than in parallel and to back off when told to. There
is no fixed published read limit. openfootage uses at most 2 concurrent requests with 0.2 s spacing, retries 429/5xx
with jittered backoff, and treats the HTTP-200 body `cirrussearch-too-busy-error` the same way (search load shedding,
observed on 2026-12-19).

## Search mapping

- `GET https://commons.wikimedia.org/w/api.php` with `action=query`, `format=json`, `formatversion=2`,
  `generator=search`, `gsrsearch="<query> filetype:video"`, `gsrnamespace=6`, `gsrlimit`, `gsroffset`,
  `prop=imageinfo`, `iiprop=url|size|mime|mediatype|extmetadata`, `iiextmetadatafilter=<the fields below>`,
  `iiextmetadatalanguage=en`, `iiurlwidth=320`.
- Any `name:value` token in the user query (CirrusSearch keywords such as `filetype:`, `insource:`, `deepcat:`, and
  namespace prefixes such as `File:`) is removed, so callers cannot change the namespace or media type. Tokens that
  start with a digit (`10:30`) are kept.
- `query.pages` is unordered; pages are sorted by `index` (search rank). `native_count` is the number of pages
  returned. A page without `imageinfo` becomes a clip with `unusable_reason="no imageinfo"`; a page whose
  `mediatype` is not `VIDEO` gets `unusable_reason="not a video (…)"`. A page without a title, or a malformed record, becomes an unusable placeholder clip (never dropped).
- The result is exhausted when the response has no `continue.gsroffset`. A body without `query` is an empty,
  exhausted page.
- Paging: offsets up to 10,000 (verified: `gsroffset=9990&gsrlimit=50` returns 10 results and no continuation;
  `gsroffset=10000` returns HTTP 200 with `cirrussearch-offset-too-large`). The provider clamps `gsrlimit` to the cap,
  answers offsets at or beyond it without a request, and maps the `offset-too-large` body to `DEEP_PAGING_LIMIT`.
- Clip fields: `clip_id` = page title without `File:`, NFC; `title` = `ObjectName`, else the file name without its
  extension; `description` = `ImageDescription` without HTML, at most 500 characters; `duration_s`, `width`, `height` from `imageinfo`;
  `page_url` = `descriptionurl`; `thumbnail_url` = `thumburl` without `utm_*` parameters; `creator` = `Artist`
  without HTML (else `Credit`, shortened); `date` = `DateTimeOriginal` without HTML, at most 32 characters.

## License mapping

Confidence is `explicit-per-item` for every recognised tag (per-file and community-reviewed).

1. `NonFree == "true"` → unknown license, `commercial_use=None`, with a "marked non-free" source statement.
2. `License` code via `from_commons_code`: `cc-by*-<version>[-<port>]` → the unported CC id (the port URL is kept as
   `url`); `cc-zero` → CC0; `cc-pd-mark`/`pdm` → PD mark; `pd-usgov*` → `us-gov-work` with the US jurisdiction note;
   `pd-old*`/`pd-art*`/`pd-us-expired` → `pd-expired`; any other `pd*` (including the common bare `pd`) →
   `pd-unspecified`.
3. Else `LicenseUrl` via `from_cc_url`.
4. Else `LicenseShortName == "Public domain"` → `pd-unspecified`.
5. Else unknown, with `LicenseShortName` as the source statement.

`AttributionRequired == "true"` makes `attribution_required` true when the license id says otherwise; `"false"` never
relaxes it. `Restrictions` is split on `|`: `trademarked` and `insignia` → `trademark_insignia`, `personality` →
`publicity_likeness`; other tokens (for example `ngo`) are listed in `source_statement`. A `pd-textlogo`/`pd-logo` licence also adds `trademark_insignia`. `alternatives` stay
empty: `extmetadata` reports one license per file.

## Details and renditions

`prop=imageinfo|videoinfo`, `viprop=derivatives`, `titles=File:<clip_id>`.

- `original`: the uploaded file (`url` without `utm_*`), container from the MIME type (`video/webm` → `webm`,
  `application/ogg` → `ogv`), with width, height and byte size.
- Transcodes: every derivative except DASH manifests, id `<container>-<height>p` (`webm-480p`, `mov-360p`), hosted on
  `upload.wikimedia.org/wikipedia/commons/transcoded/…`. If two codecs share a container and height, the first wins.
- `best` = `original`; `smallest` = the lowest-height transcode, or `original` when there are none.
- A `missing` or `invalid` page → `CLIP_NOT_FOUND`.

## Open verification items

- `Restrictions` separator: **verified** `|` (live values `trademarked|personality`, `personality|trademarked`).
- `iiurlwidth` thumbnails for video: **verified**; `thumburl` is a JPEG on `thumb.wikimedia.org`, with `utm_*`
  parameters that are stripped.
- `max_offset=10_000`: **verified** (see Search mapping).
- `pd-usgov*` codes: files tagged `{{PD-USGov-NASA}}` reported `License: pd` in live samples, so they map to
  `pd-unspecified`; the `pd-usgov*` mapping is kept for files whose `License` carries the specific code.
- `NonFree`: no live sample on Commons (Commons hosts only free files); the golden uses a constructed value.
