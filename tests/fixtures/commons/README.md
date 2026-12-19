# Wikimedia Commons fixtures

Trimmed upstream responses used by the `commons` provider tests, recorded once from
`https://commons.wikimedia.org/w/api.php` on 2026-12-19 with the openfootage User-Agent. Third-party metadata in these
files (titles, descriptions, artist names) belongs to its authors and is not covered by the project's license.

Trimming applied to every file: removed `thumbattribs`, `responsiveUrls`, `descriptionshorturl`, `thumbwidth`,
`thumbheight`, the `hidden` markers in `extmetadata`, `servedby` and `docref`; long `ImageDescription` values cut to
about 240 characters; `Credit` values that only link to a video-hosting page removed.

| File | Request |
|---|---|
| `search_page.json` | `generator=search`, `gsrsearch=apollo 11 filetype:video`, `gsrnamespace=6`, `gsrlimit=5`, `gsroffset=0`, `prop=imageinfo` with the provider's `iiprop`/`iiextmetadatafilter`/`iiurlwidth=320`. Pages arrive unordered; `index` is the search rank. |
| `search_restrictions.json` | Same parameters, `gsrsearch=hastemplate:Trademarked hastemplate:Personality_rights filetype:video`, `gsrlimit=3`; kept the page with `Restrictions: personality\|trademarked`. |
| `search_empty.json` | A query with no hits: the body has no `query` key at all. |
| `details.json` | `prop=imageinfo\|videoinfo`, `viprop=derivatives`, `titles=File:Apollo 4 separation of interstage ring.webm`. |
| `error_too_busy.json` | Body served with **HTTP 200** for two searches in a row (`cirrussearch-too-busy-error`); a later identical request succeeded. |
| `error_offset_too_large.json` | Body served with **HTTP 200** for `gsroffset=10000` (`cirrussearch-offset-too-large`). |

The unusable-record case in the tests is derived from `search_page.json` by deleting one page's `imageinfo`.
License goldens in `../licenses/commons/` are trimmed pages from these files; where a golden needs a tag that the
recorded pages do not carry (`pd-usgov-nasa`, `NonFree`, CC BY-SA), the test changes only that `extmetadata` value.
