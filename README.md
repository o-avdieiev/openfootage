# openfootage

Search openly licensed and public-domain video footage and still images across several archives, and get a license you can check for every result.

[![CI](https://github.com/o-avdieiev/openfootage/actions/workflows/ci.yml/badge.svg)](https://github.com/o-avdieiev/openfootage/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python 3.11–3.14](https://img.shields.io/badge/python-3.11%E2%80%933.14-blue.svg)

openfootage is an [MCP](https://modelcontextprotocol.io) server and a command-line tool. One query searches several archives in parallel, for video (the default), still images or both. Every result says what its license allows, how sure that claim is, and what to watch out for. When the license is unknown, the result says so instead of guessing.

> **Status: alpha (0.x).** Tool names and parameters are stable within a minor version; see [Stability](#stability).

## Contents

- [Sources](#sources)
- [Install](#install)
- [Tools](#tools)
- [CLI](#cli)
- [Configuration](#configuration)
- [How licenses are reported](#how-licenses-are-reported)
- [Downloads](#downloads)
- [Stability](#stability)
- [Trademarks and affiliation](#trademarks-and-affiliation)
- [Privacy](#privacy)
- [Contributing](#contributing)

## Sources

| id | Source | Media | Default | License notes |
|---|---|---|---|---|
| `nasa` | [NASA Image and Video Library](https://images.nasa.gov) | video, image | on | US government works, public domain in the US. NASA insignia, endorsement and likeness rules still apply. JPL, contractor and partner material, and any rights text NASA's own pointer does not explain, is reported under NASA's media guidelines (credit required, commercial use unknown). |
| `commons` | [Wikimedia Commons](https://commons.wikimedia.org) | video, image | on | Per-file Creative Commons licenses and public-domain tags, reviewed by the community. |
| `internet_archive` | [Internet Archive](https://archive.org) | video, image | on | Only the Prelinger, FedFlix, US government films and NASA collections. Rights are as asserted by uploaders. |
| `loc` | [Library of Congress](https://www.loc.gov) | video, image | **off** | Search results carry no rights field, so every hit is "unknown" until you open its details. There, only an unqualified "No known restrictions" statement counts. Enable it with `OPENFOOTAGE_ENABLED_SOURCES`. |
| `pexels` | [Pexels](https://www.pexels.com) | video, image | with `OPENFOOTAGE_PEXELS_API_KEY` | Pexels License: commercial use and edits, no attribution required; no sale of unaltered copies, people and trademark limits. Not yet verified live. |
| `pixabay` | [Pixabay](https://pixabay.com) | video, image | with `OPENFOOTAGE_PIXABAY_API_KEY` | Pixabay Content License: commercial use and edits, no attribution required; no standalone resale. AI-generated items are flagged and hidden by default. |
| `noaa_oer` | [NOAA Ocean Exploration video](https://www.ncei.noaa.gov/access/ocean-exploration/video/) | video | on | US government works (source default). Partner collections, credits naming anyone but NOAA, and copyright notices downgrade it. 360p MP4 only. |
| `europeana` | [Europeana](https://www.europeana.eu) | video, image | with `OPENFOOTAGE_EUROPEANA_API_KEY` | Per-item rights URIs: CC0, PDM, CC BY/BY-SA usable; NC/ND kept restrictive; rightsstatements.org statements unknown. Only files on verified museum, library and archive hosts are usable. |
| `nara` | [US National Archives Catalog](https://catalog.archives.gov) | video, image | with `OPENFOOTAGE_NARA_API_KEY` | Only an `Unrestricted` use status with no restriction or copyright evidence counts as "no known restrictions" (inferred); never mapped to US government work. Not yet verified live. |
| `dvids` | [DVIDS](https://www.dvidshub.net) | video, image | with `OPENFOOTAGE_DVIDS_API_KEY` | US military media: inferred US government work, downgraded by contractor, company, allied-military or courtesy credits; a copyright notice makes it unknown. |
| `openverse` | [Openverse](https://openverse.org) | image | with `OPENFOOTAGE_OPENVERSE_CLIENT_ID` **and** `OPENFOOTAGE_OPENVERSE_CLIENT_SECRET` | Per-item CC licenses and public-domain marks as Openverse reports them (uploader-asserted, or collection default for museums). Off without both credentials: anonymous access allows only 10 searches a day. |
| `unsplash` | [Unsplash](https://unsplash.com) | image | with `OPENFOOTAGE_UNSPLASH_API_KEY` | Unsplash License: commercial use and edits; the API guidelines require a credit; no sale of unaltered copies. Only photos explicitly marked as not premium are usable. Not yet verified live. |
| `smithsonian` | [Smithsonian Open Access](https://www.si.edu/openaccess) | image | with `OPENFOOTAGE_SMITHSONIAN_API_KEY` | CC0 images only: the record and the image must both say CC0, with no copyright notice. |
| `aic` | [Art Institute of Chicago](https://www.artic.edu) | image | on | Images of public-domain works, released under CC0 (per-item flag). |
| `cleveland` | [Cleveland Museum of Art](https://www.clevelandart.org) | image | on | CC0 Open Access works only (per-item flag). |
| `wellcome` | [Wellcome Collection](https://wellcomecollection.org) | image | on | Per-image license: Public Domain Mark, CC0 and CC BY usable, NC/ND kept restrictive, in-copyright unknown. |
| `coverr` | [Coverr](https://coverr.co) | video | with `OPENFOOTAGE_COVERR_API_KEY` | Coverr License: commercial use; the free API tier needs one credit link per post. Only items explicitly marked as not premium are usable. Not yet verified live. |

Openverse image search is provided through the [Openverse](https://openverse.org) API; check each license on the item's own page.

Per-source notes (terms, rate limits, mapping rules): [docs/sources](docs/sources/README.md). Run `list_sources` (or `openfootage sources`) to see what is enabled on your machine and why a source is off.

## Install

openfootage needs [uv](https://docs.astral.sh/uv/getting-started/installation/). `uvx` downloads openfootage and runs it in an isolated environment; there is nothing else to install.

> **From source for now.** The PyPI package is not published yet. Until it is, every snippet below runs openfootage straight from GitHub with `uvx --from git+https://github.com/o-avdieiev/openfootage openfootage serve`. Once the package is on PyPI (coming soon), the shorter `uvx openfootage serve` works and the `args` become `["openfootage", "serve"]`.

### Claude Code

```bash
claude mcp add --transport stdio openfootage -- uvx --from git+https://github.com/o-avdieiev/openfootage openfootage serve
```

Pass settings with `--env`, for example `--env OPENFOOTAGE_CONTACT=you@example.com` before the server name. From PyPI (coming soon):

```bash
claude mcp add --transport stdio openfootage -- uvx openfootage serve
```

### Project `.mcp.json` (Claude Code, shared with your team)

```json
{
  "mcpServers": {
    "openfootage": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/o-avdieiev/openfootage", "openfootage", "serve"],
      "env": {}
    }
  }
}
```

### Claude Desktop

Add this to `claude_desktop_config.json` (Settings → Developer → Edit Config), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "openfootage": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/o-avdieiev/openfootage", "openfootage", "serve"]
    }
  }
}
```

### Cursor

Add this to `.cursor/mcp.json` in your project, or to `~/.cursor/mcp.json` for every project:

```json
{
  "mcpServers": {
    "openfootage": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/o-avdieiev/openfootage", "openfootage", "serve"]
    }
  }
}
```

Copies of these snippets are in [examples/](examples/). In v0.1 the server speaks MCP over **stdio** only.

## Tools

| Tool | What it does | Annotations |
|---|---|---|
| `list_sources` | Lists every source: `id`, `name`, `enabled`, `disabled_reason`, `origin` (`builtin` or `external`), `license_summary`, `homepage`, `terms_url` and `media_types` (`video`, `image`), plus `warnings` from provider loading. | read-only, closed-world |
| `search_footage` | Searches the enabled sources in parallel for video (default) and/or still images and returns compact, license-aware hits. | read-only, open-world |
| `get_clip_details` | Full metadata for one item (video or image): description, creator, date, size and duration, the full license (caveats and `attribution_text` included) and the downloadable renditions. | read-only, open-world |
| `download_clip` | Downloads one rendition of a video or image and writes a `.license.json` sidecar next to it. | not read-only, not destructive, idempotent, open-world |

The tool names predate still images and are kept so existing client configs keep working: a "clip" is any item, video or image.

Every tool returns structured content with an output schema, so clients can rely on the field names below.

### `search_footage`

| Parameter | Default | Meaning |
|---|---|---|
| `query` | required | Free text, 1–200 characters. |
| `media_types` | `["video"]` | `["image"]` for still images, `["video", "image"]` for both. Video stays the default so a footage search is never flooded with stills. |
| `sources` | all enabled with those media types | List of source ids, e.g. `["nasa", "commons"]`. A source without any requested media type is an `invalid_argument` error. |
| `commercial_only` | `true` | Hide results whose license does not clearly allow commercial use. |
| `include_unknown` | `false` | With `commercial_only`, also show results whose commercial use is unknown (`null`). |
| `min_confidence` | `"inferred"` | Hide commercial-use claims below this confidence. Applies only when `commercial_only` is `true`. |
| `min_height` | none | Minimum frame height in pixels. |
| `min_width` | none | Minimum frame width in pixels (1–15360). |
| `orientation` | none | `landscape`, `portrait` or `square` (aspect ratio 0.9–1.1), computed from width and height. |
| `min_duration_s`, `max_duration_s` | none | Duration bounds in seconds. Video only: images never fail them. |
| `strict_filters` | `false` | Hide results whose size or duration is unknown, instead of showing them with `unverified_filters`. |
| `exclude_ai_generated` | `true` | Hide items the source flags as made with generative AI (counted in `hidden.filtered`). |
| `limit` | `10` | Hits per page, 1–50. |
| `cursor` | none | `next_cursor` from the previous page, with the same query and filters. |

The result has `schema_version` and `hits`. Each hit has `source`, `clip_id`, `media_type` (`video` or `image`), `title` (at most 120 characters), `duration_s` (`null` for images), `width`, `height`, a compact `license` (`id`, `commercial_use`, `confidence`, sorted `caveats`), `page_url`, `thumbnail_url`, `origin` and `unverified_filters`. Hits carry no attribution text, to keep pages small: the credit line is in `get_clip_details` (`clip.license.attribution_text`) and in the `.license.json` sidecar of every download. The result also has:

- `next_cursor`: pass it back to get the next page. It is `null` when every source is exhausted. A page can hold fewer than `limit` hits, so keep going while `next_cursor` is not `null`.
- `warnings`: sources that failed, timed out or hit a paging limit. A failed source is a warning; it never looks like an empty result.
- `hidden`: how many results were filtered out, and why (`non_commercial`, `unknown_license`, `low_confidence`, `filtered`, `unverified`, `duplicates`).

Search never fetches per-item details, so some metadata is missing from hits (NASA search has no duration or resolution; the Internet Archive has no resolution). A missing value passes a filter and is listed in `unverified_filters`. Use `get_clip_details` for full metadata.

### `get_clip_details` and `download_clip`

Both take `source` and `clip_id` from a hit. `get_clip_details` returns `schema_version`, `clip` (`source`, `clip_id`, `media_type`, `origin`, `unusable_reason`, `title`, `description`, `duration_s`, `width`, `height`, `thumbnail_url`, `page_url`, `creator`, `date` and the full `license`) and `renditions` (`id`, `url`, `container`, `width`, `height`, `bytes`, `checksum`; unknown values are `null`).

`download_clip` also takes `rendition`: a rendition id from `get_clip_details`, or `best` (the default, the largest) or `smallest`. For images, `best` and `smallest` choose among web formats (JPEG, PNG, WebP, GIF, AVIF); TIFF and SVG renditions are downloaded only by their id. It returns `path`, `sidecar_path`, `bytes`, `sha256`, the concrete `rendition` id, `already_present` and the full `license`.

Errors come back as tool errors with a message written for the model, for example `Unknown source 'x'. Call list_sources to see the available sources.` All error codes are listed in [docs/architecture.md](docs/architecture.md#errors).

## CLI

The same features are available in the terminal. Every command except `serve` accepts `--json`, which prints the same structured output the MCP tools return; without it, results are shown as tables. The search table fits 80 columns: source and clip id share a cell (ids wrap but are never cut), long titles end in `…`, a `type` column says `vid` or `img`, length is `m:ss` with the frame size (`WxH`, or the height) below (images show the size only), and commercial use sits above its confidence; `details` shows the full license.

```bash
# from source for now; once on PyPI: uvx openfootage --help
uvx --from git+https://github.com/o-avdieiev/openfootage openfootage --help

openfootage sources
openfootage search "apollo moon landing" --limit 5
openfootage search "ocean" -s commons --limit 3 --json
openfootage search "city traffic" -s commons -s nasa --min-height 1080
openfootage search "lighthouse" --type image --min-width 2000 --orientation landscape
openfootage search "apollo 11" --type all
openfootage search "industrial film" -s internet_archive --include-unknown
openfootage details commons "Ocean in Sommaroy.webm"
openfootage download commons "Ocean in Sommaroy.webm" --rendition smallest --download-dir ./footage
openfootage serve      # MCP server on stdio
```

Clip ids may contain spaces (NASA ids are titles, Commons ids are file names), so quote them. A search page ends with the cursor for the next one (`More results: repeat the search with --cursor …`). Trimmed real output of `openfootage search "ocean" -s commons --limit 3 --json`, recorded with v0.2 on 2026-12-19 (schema 1; schema 2 adds `media_type` and `width` to every hit):

```json
{
  "schema_version": "1",
  "hits": [
    {
      "source": "commons",
      "clip_id": "Ocean in Sommaroy.webm",
      "title": "Ocean in Sommaroy",
      "duration_s": 15.472,
      "height": 1080,
      "license": {"id": "CC0-1.0", "commercial_use": true, "confidence": "explicit-per-item"},
      "page_url": "https://commons.wikimedia.org/wiki/File:Ocean_in_Sommaroy.webm",
      "thumbnail_url": "https://thumb.wikimedia.org/wikipedia/commons/thumb/5/5d/Ocean_in_Sommaroy.webm/330px-Ocean_in_Sommaroy.webm.jpg",
      "origin": "builtin",
      "unverified_filters": []
    }
  ],
  "next_cursor": "eyJ2IjoxLCJxaCI6…",
  "warnings": [],
  "hidden": {"non_commercial": 0, "unknown_license": 0, "low_confidence": 0, "filtered": 0, "unverified": 0, "duplicates": 0}
}
```

`openfootage details commons "Ocean in Sommaroy.webm"` then shows the full license (`CC0-1.0`, basis `cc0`), the credit line `"Ocean in Sommaroy" — courtesy User: Netha Hussain, via Wikimedia Commons (CC0 1.0). Source: https://commons.wikimedia.org/wiki/File:Ocean_in_Sommaroy.webm` and the renditions (`original`, `webm-240p`, `mov-360p`, …).

| Command | Options |
|---|---|
| `sources` | `--json`. The table lists each source's media types. |
| `search QUERY` | `-s`/`--source ID` (repeatable; default: every enabled source), `-t`/`--type video\|image\|all` (repeatable; default `video`, `all` = both), `--all-licenses` (turns `commercial_only` off), `--include-unknown`, `--min-confidence LEVEL` (default `inferred`), `--min-height PX`, `--min-width PX`, `--orientation landscape\|portrait\|square`, `--min-duration S`, `--max-duration S` (video only), `--strict-filters`, `--allow-ai` (turns `exclude_ai_generated` off), `--limit N` (1–50, default 10), `--cursor CURSOR`, `--json` |
| `details SOURCE CLIP_ID` | `--json` |
| `download SOURCE CLIP_ID` | `--rendition ID` (`best` by default, or `smallest`, or a rendition id from `details`), `--download-dir PATH`, `--max-bytes N`, `--json` |
| `serve` | Runs the MCP server over stdio. No options. |

Errors go to stderr as `Error: <message>`; source warnings are printed with the results as `Warning (<code>): <message>`, and `Hidden: …` lists what the filters removed. The exit code is 2 for a user error (`invalid_argument`, `invalid_cursor`, `unknown_source`, `source_disabled`, `missing_api_key`, `api_key_rejected`, `clip_not_found`, `rendition_not_found`, `download_too_large`) and 1 for anything else (upstream, timeout or download failures, internal errors). A search in which a source fails still exits 0 and reports the failure as a warning. `openfootage` with no command prints help and exits 0.

## Configuration

Every setting is optional and comes from an environment variable. [.env.example](.env.example) lists them all. openfootage does not read `.env` files itself. Supply settings and API keys in one of these ways:

- in the `env` block of your MCP client config:

  ```json
  "env": {
    "OPENFOOTAGE_PIXABAY_API_KEY": "<your key>",
    "OPENFOOTAGE_SMITHSONIAN_API_KEY": "<your key>"
  }
  ```

- from an uncommitted `.env` file, in a checkout of this repository: `uv run --env-file .env openfootage serve` (or `search`, `sources`, …). Copy [.env.example](.env.example) to start one;
- as variables in your shell.

| Variable | Default | Meaning |
|---|---|---|
| `OPENFOOTAGE_DOWNLOAD_DIR` | `<your Downloads folder>/openfootage` | Where downloads are written. Never the current directory. |
| `OPENFOOTAGE_CONTACT` | none | Email or URL appended to the User-Agent sent to the archives. Recommended if you search a lot. |
| `OPENFOOTAGE_ENABLED_SOURCES` | every source marked on in [Sources](#sources) (keyed sources only with their key) | Comma-separated source ids. Replaces the defaults, e.g. `nasa,commons,loc`. |
| `OPENFOOTAGE_DISABLE_EXTERNAL_PROVIDERS` | `0` | Set to `1` to skip third-party providers installed through the `openfootage.providers` entry point. |
| `OPENFOOTAGE_PROVIDER_TIMEOUT_S` | `8` | Per-request timeout in seconds for each source (at most 60); a whole search is bounded by `OPENFOOTAGE_SEARCH_DEADLINE_S`. |
| `OPENFOOTAGE_SEARCH_DEADLINE_S` | `20` | Overall search deadline in seconds (at most 120). Sources still running then are reported as warnings. |
| `OPENFOOTAGE_MAX_DOWNLOAD_BYTES` | `2147483648` (2 GiB) | Largest video download accepted. |
| `OPENFOOTAGE_MAX_IMAGE_BYTES` | `209715200` (200 MiB) | Largest still-image download accepted. |
| `OPENFOOTAGE_CACHE_TTL_S` | `600` | How long upstream responses stay in the in-memory cache, in seconds. |
| `OPENFOOTAGE_CACHE_MAX_BYTES` | `33554432` (32 MiB) | Size bound of the in-memory cache. |
| `OPENFOOTAGE_LOG_LEVEL` | `WARNING` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Logs go to stderr, with secrets redacted. |
| `OPENFOOTAGE_PEXELS_API_KEY` | none | Free Pexels API key. Without it the `pexels` source is disabled. |
| `OPENFOOTAGE_PIXABAY_API_KEY` | none | Free Pixabay API key. Without it the `pixabay` source is disabled. |
| `OPENFOOTAGE_DVIDS_API_KEY` | none | Free DVIDS API key. Without it the `dvids` source is disabled. |
| `OPENFOOTAGE_NARA_API_KEY` | none | Free National Archives Catalog API key (requested by email). Without it the `nara` source is disabled. |
| `OPENFOOTAGE_EUROPEANA_API_KEY` | none | Free Europeana API key. Without it the `europeana` source is disabled. |
| `OPENFOOTAGE_UNSPLASH_API_KEY` | none | Free Unsplash access key. Without it the `unsplash` source is disabled. |
| `OPENFOOTAGE_COVERR_API_KEY` | none | Free Coverr API key (requested by email). Without it the `coverr` source is disabled. |
| `OPENFOOTAGE_SMITHSONIAN_API_KEY` | none | Free api.data.gov key for Smithsonian Open Access. Without it the `smithsonian` source is disabled. |
| `OPENFOOTAGE_OPENVERSE_CLIENT_ID` | none | Openverse registered client id. Needed together with the secret below. |
| `OPENFOOTAGE_OPENVERSE_CLIENT_SECRET` | none | Openverse registered client secret. Without both values the `openverse` source does not work. |

API keys are secrets: never put them in a file you commit, including a shared `.mcp.json`. openfootage never logs them or puts them in errors, cursors, cache keys or sidecars. A source whose key is missing is listed by `list_sources` as disabled with `missing API key: set OPENFOOTAGE_<X>_API_KEY`; a key the source refuses gives the `api_key_rejected` error.

## How licenses are reported

Every result carries a structured license:

- **Tri-state flags.** `commercial_use`, `derivatives_allowed`, `attribution_required` and `share_alike` are `true`, `false` or `null`. **`null` means unknown, not "allowed".** A flag is `true` or `false` only when the license text or a documented source policy says so.
- **`basis`** says where the claim comes from: `us-gov-work`, `cc-license`, `cc0`, `pd-mark`, `pd-expired`, `pd-unspecified`, `rightsstatements`, `agency-policy`, `uploader-asserted`, `platform-license` or `unknown`.
- **`confidence`** says how far to trust it, from highest to lowest: `explicit-per-item`, `source-default`, `collection-default`, `uploader-asserted`, `inferred`, `unknown`.
- **`caveats`** name rights the license does not cover: `trademark_insignia`, `no_endorsement`, `publicity_likeness`, `third_party_content`, `contractor_made`, `music_rights`; and `ai_generated`, a disclosure that the source flags the item as AI-made (hidden by default, see `exclude_ai_generated`).
- **Images are licensed per item exactly like video.** The same fields and rules apply to every media type.
- **Third-party downgrade.** If a clip contains third-party or contractor material, `commercial_use` becomes `null` and confidence is capped at `inferred`, whatever the source's general policy says.
- **`attribution_text`** is a ready-made credit line: title, author, license and source for Creative Commons; a courtesy credit for public domain; a "verify before use" line for unknown licenses.
- **`hidden`** counts tell you what the filters removed, so an empty page never silently means "nothing exists".

With the default `commercial_only=true`, results with `commercial_use=false` are hidden (`hidden.non_commercial`); results with `commercial_use=null` are hidden (`hidden.unknown_license`) unless you set `include_unknown=true`; and results below `min_confidence` are hidden (`hidden.low_confidence`). Set `commercial_only=false` (CLI `--all-licenses`) to see everything, with the license fields telling you what each result allows.

**Archival Prelinger films mostly carry no license field; set `include_unknown=true` to see them and check each film yourself.** Every Prelinger item also carries the `music_rights` caveat, because soundtracks are the usual risk.

The full rules, per source, are in [docs/licensing-model.md](docs/licensing-model.md).

> **Verify licenses yourself. This is not legal advice.** openfootage reports what each archive states and applies documented, conservative rules. Archives make mistakes, uploaders can be wrong, and public-domain status differs between countries. Check the source page and the license before you publish anything.

## Downloads

- You pass `source`, `clip_id` and a rendition id (or `best`/`smallest`), never a URL. Downloads only go to HTTPS hosts on the source's allowlist, and every redirect is checked too.
- The content type and the first bytes must match the item's media type: video formats for a video, image formats (JPEG, PNG, GIF, WebP, TIFF, AVIF, or SVG served as `image/svg+xml`) for an image; an image never passes as a video or the other way round. The size is capped (`OPENFOOTAGE_MAX_DOWNLOAD_BYTES` for video, `OPENFOOTAGE_MAX_IMAGE_BYTES` for images, CLI `--max-bytes` for either). A checksum supplied by the source is verified.
- SVG files are never parsed or executed by openfootage. Use them as images (for example through Remotion's `<Img>`); never inline untrusted SVG into a page.
- Files are named `<source>-<hash>-<title-slug>.<ext>` inside the download folder and written atomically.
- Each file gets a `<file>.license.json` sidecar (schema `openfootage.sidecar/2`; `/1` sidecars from earlier versions are still recognised) with the source, clip id, media type, title, page URL, media URL, rendition, the full license, attribution text, retrieval time (UTC) and SHA-256. Keep it with the file as your record of where the file came from.
- Downloading the same rendition again returns the existing file with `already_present=true` and transfers nothing. The result carries the clip's current license; if it differs from the one recorded in the sidecar, the sidecar is updated (`retrieved_at` stays, `license_checked_at` is added).

## Stability

openfootage follows SemVer from 0.1.0. During 0.x, tool names and existing parameters do not change within a minor version; new optional parameters may arrive in a patch release; renames and removals happen only in a minor release and are marked BREAKING in the release notes. `schema_version` on search results and clip details changes with any breaking change of shape.

## Trademarks and affiliation

openfootage is an independent project. It is not affiliated with, sponsored by or endorsed by NASA, the Wikimedia Foundation, the Internet Archive, the Library of Congress, Openverse or any other archive, museum, agency or stock site listed under [Sources](#sources). Their names are used only to identify the sources openfootage searches, and this project uses none of their logos. NASA's name and insignia must not be used to suggest endorsement; the `trademark_insignia` and `no_endorsement` caveats exist for this reason.

## Privacy

- Your search queries, and the ids of clips you look up or download, are sent to the third-party archives listed above. Their privacy policies apply.
- Requests carry a User-Agent naming openfootage and its repository, plus `OPENFOOTAGE_CONTACT` if you set it. Nothing else about you is sent.
- openfootage has **no telemetry** and talks to no server of its own. Responses are cached in memory only, for the lifetime of the process.

## Contributing

Contributions are welcome, especially new sources. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/adding-a-provider.md](docs/adding-a-provider.md). Please follow the [Code of Conduct](CODE_OF_CONDUCT.md), and report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

More documentation: [architecture](docs/architecture.md), [licensing model](docs/licensing-model.md), [sources](docs/sources/README.md), [design decisions](docs/adr/0001-provider-protocol.md).

## License

[Apache License 2.0](LICENSE).
