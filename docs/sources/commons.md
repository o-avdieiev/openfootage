# Wikimedia Commons (`commons`)

Status: implemented, enabled by default. Media types: video and image (since v0.3).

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

Two lanes, one request per window each: the video lane appends `filetype:video`, the image lane
`filetype:bitmap|drawing` (photos, scans, GIF/PNG/WebP and SVG drawings). The OR form was **verified** on 2026-12-19:
`lighthouse filetype:bitmap|drawing` → 109,989 hits, `lighthouse filetype:bitmap` → 109,702. Everything below
applies to both lanes unless it says otherwise.

- `GET https://commons.wikimedia.org/w/api.php` with `action=query`, `format=json`, `formatversion=2`,
  `generator=search`, `gsrsearch="<query> filetype:video"`, `gsrnamespace=6`, `gsrlimit`, `gsroffset`,
  `prop=imageinfo`, `iiprop=url|size|mime|mediatype|extmetadata`, `iiextmetadatafilter=<the fields below>`,
  `iiextmetadatalanguage=en`, `iiurlwidth=320`.
- Any `name:value` token in the user query (CirrusSearch keywords such as `filetype:`, `insource:`, `deepcat:`, and
  namespace prefixes such as `File:`) is removed, so callers cannot change the namespace or media type. Tokens that
  start with a digit (`10:30`) are kept.
- `query.pages` is unordered; pages are sorted by `index` (search rank). `native_count` is the number of pages
  returned. A page without `imageinfo` becomes a clip with `unusable_reason="no imageinfo"`; a page whose
  `mediatype` does not belong to the lane gets `unusable_reason="not a video (…)"` (video lane, anything but
`VIDEO`) or `"not an image (…)"` (image lane, anything but `BITMAP`/`DRAWING`; for example AUDIO, OFFICE/PDF,
MULTIMEDIA). A page without a title, or a malformed record, becomes an unusable placeholder clip (never dropped).
- The result is exhausted when the response has no `continue.gsroffset`. A body without `query` is an empty,
  exhausted page.
- Paging: offsets up to 10,000 (verified: `gsroffset=9990&gsrlimit=50` returns 10 results and no continuation;
  `gsroffset=10000` returns HTTP 200 with `cirrussearch-offset-too-large`). The provider clamps `gsrlimit` to the cap,
  answers offsets at or beyond it without a request, and maps the `offset-too-large` body to `DEEP_PAGING_LIMIT`.
- Image clips: `media_type=image`, `duration_s=null` (an animated GIF's duration is ignored).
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
`publicity_likeness`; other tokens (for example `ngo`) are listed in `source_statement`. A `pd-textlogo`/`pd-logo` licence also adds `trademark_insignia`. A `pd-algorithm` licence
(`{{PD-algorithm}}`, used for computer- and AI-generated works) adds the `ai_generated` caveat, so the default
`exclude_ai_generated` hides it. Images use exactly the same rules as video: `NonFree`, trademark, personality and
insignia restrictions apply unchanged. `alternatives` stay
empty: `extmetadata` reports one license per file.

## Details and renditions

`prop=imageinfo|videoinfo`, `viprop=derivatives`, `iiurlwidth=3840`, `titles=File:<clip_id>`. The media type comes
from the file's `mediatype` (`BITMAP`/`DRAWING` → image, else video), so one id never names both. Commons snaps
thumbnail widths to standard steps (`iiurlwidth=320` answers `330px-`), so the details preview thumbnail is the
`330px-` form of the returned thumbnail.

### Video

- `original`: the uploaded file (`url` without `utm_*`), container from the MIME type (`video/webm` → `webm`,
  `application/ogg` → `ogv`), with width, height and byte size.
- Transcodes: every derivative except DASH manifests, id `<container>-<height>p` (`webm-480p`, `mov-360p`), hosted on
  `upload.wikimedia.org/wikipedia/commons/transcoded/…`. If two codecs share a container and height, the first wins.
- `best` = `original`; `smallest` = the lowest-height transcode, or `original` when there are none.
- A `missing` or `invalid` page → `CLIP_NOT_FOUND`.

### Images

- `original`: the upload, when its MIME type is an image container (`jpg`, `png`, `gif`, `webp`, `avif`, `tif`,
  `svg`); DjVu, XCF and other formats are not offered as originals. `tif` and `svg` are chosen only by explicit id.
- `w3840` and `w1920`: thumbnails on `thumb.wikimedia.org` (JPEG for photos and TIFF, PNG for SVG; the extension of
  the thumbnail URL decides the container). The `w3840` URL is the API's `thumburl`; `w1920` is the same URL with
  `1920px-` (TIFF/multi-page prefixes such as `lossy-page1-` are kept). A bitmap gets a thumbnail only when it is
  wider than that width (Commons does not upscale); an SVG gets both at any size. Height is computed from the
  aspect ratio. Both widths were **verified** live (HTTP 200, `image/jpeg`).
- `best` = largest web-renderable rendition (the original JPEG/PNG, else `w3840`); `smallest` = the narrowest
  web-renderable rendition (thumbnails have no byte size, so the byte-based generic rule would pick the original).
- Download hosts: `upload.wikimedia.org` and `thumb.wikimedia.org` (exact hosts from the fixtures).

## Open verification items

- `Restrictions` separator: **verified** `|` (live values `trademarked|personality`, `personality|trademarked`).
- `iiurlwidth` thumbnails for video: **verified**; `thumburl` is a JPEG on `thumb.wikimedia.org`, with `utm_*`
  parameters that are stripped.
- `max_offset=10_000`: **verified** (see Search mapping).
- `pd-usgov*` codes: files tagged `{{PD-USGov-NASA}}` reported `License: pd` in live samples, so they map to
  `pd-unspecified`; the `pd-usgov*` mapping is kept for files whose `License` carries the specific code.
- `NonFree`: no live sample on Commons (Commons hosts only free files); the golden uses a constructed value.
