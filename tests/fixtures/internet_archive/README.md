# Internet Archive fixtures

Trimmed upstream responses used by the `internet_archive` provider tests. Third-party metadata in these files belongs
to its authors and is not covered by the project's license.

All files were recorded live on 2026-12-19 with a descriptive `User-Agent` and then trimmed:

| File | Request | Trimming |
|---|---|---|
| `search_apollo.json` | `GET https://archive.org/advancedsearch.php?q=(apollo) AND mediatype:movies AND collection:(prelinger OR FedFlix OR usgovfilms OR nasa)&fl[]=<11 fields>&sort[]=downloads desc,identifier asc&rows=10&page=1&output=json` | `responseHeader` reduced to a few params; descriptions cut to 200 characters; user favourite lists (`fav-*`) reduced to two per item and renamed `fav-example-user-N`; one uploader e-mail address in `creator` replaced with `uploader@example.org` (keeps the e-mail-dropping test meaningful) |
| `search_empty.json` | same endpoint, a query with no matches | `responseHeader` reduced |
| `search_error_200.json` | same endpoint, a query the backend could not answer | none: this is the whole HTTP **200** body |
| `search_deep_paging_507.json` | same endpoint, `rows=100&page=101` | none: this is the whole HTTP **507** body |
| `metadata_AboutBan1935.json` | `GET https://archive.org/metadata/AboutBan1935` | `metadata` reduced to the search fields; `files` reduced to the video files plus one thumbnail and a few non-video files; other top-level keys dropped except `server`, `dir`, `files_count` |
| `metadata_gov.ntis.ava18185vnb1.json` | `GET https://archive.org/metadata/gov.ntis.ava18185vnb1` | as above |
| `search_images_apollo.json` | `GET https://archive.org/advancedsearch.php?q=(apollo) AND mediatype:image AND collection:(nasa)&fl[]=<12 fields>&sort[]=downloads desc,identifier asc&rows=10&page=1&output=json` | as `search_apollo.json` |
| `metadata_HSF-photo-iss015e15670.json` | `GET https://archive.org/metadata/HSF-photo-iss015e15670` | `metadata` reduced to the search fields plus `mediatype`; the torrent file dropped |
| `metadata_sts110-361-004.json` | `GET https://archive.org/metadata/sts110-361-004` | as above |
| `metadata_not_found.json` | `GET https://archive.org/metadata/<unknown identifier>` | none: the API answers with `{}` and HTTP 200 |

License goldens live in `../licenses/internet_archive/`. Each file has an `origin`: records marked "live" are trimmed
advancedsearch documents from the same day (favourite lists removed, descriptions cut to 120 characters); records marked
"synthetic" are hand-written in the same shape for rules with no convenient live example (`possible-copyright-status`
values, state and university creators, a malformed CC0 URL outside the government collections).
