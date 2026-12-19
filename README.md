# openfootage

Search openly licensed and public-domain video footage across several archives, and get a license you can check for every result.

[![CI](https://github.com/o-avdieiev/openfootage/actions/workflows/ci.yml/badge.svg)](https://github.com/o-avdieiev/openfootage/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python 3.11–3.14](https://img.shields.io/badge/python-3.11%E2%80%933.14-blue.svg)

openfootage is an [MCP](https://modelcontextprotocol.io) server and a command-line tool. One query searches several archives in parallel. Every result says what its license allows, how sure that claim is, and what to watch out for. When the license is unknown, the result says so instead of guessing.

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

| id | Source | Default | License notes |
|---|---|---|---|
| `nasa` | [NASA Image and Video Library](https://images.nasa.gov) | on | US government works, public domain in the US. NASA insignia, endorsement and likeness rules still apply. JPL and partner material is flagged. |
| `commons` | [Wikimedia Commons](https://commons.wikimedia.org) | on | Per-file Creative Commons licenses and public-domain tags, reviewed by the community. |
| `internet_archive` | [Internet Archive](https://archive.org) | on | Only the Prelinger, FedFlix, US government films and NASA collections. Rights are as asserted by uploaders. |
| `loc` | [Library of Congress](https://www.loc.gov) | **off** | Search results carry no rights field, so every hit is "unknown" until you open its details. Enable it with `OPENFOOTAGE_ENABLED_SOURCES`. |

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
| `list_sources` | Lists every source: id, name, enabled, the reason if it is disabled, origin (`builtin` or `external`), license summary, homepage and terms URL, plus any provider-loading warnings. | read-only |
| `search_footage` | Searches the enabled sources in parallel and returns compact, license-aware hits. | read-only, open-world |
| `get_clip_details` | Full metadata for one clip: description, renditions with ids and sizes, and the full license with caveats. | read-only, open-world |
| `download_clip` | Downloads one rendition and writes a `.license.json` sidecar next to it. | not read-only, not destructive, idempotent, open-world |

### `search_footage`

| Parameter | Default | Meaning |
|---|---|---|
| `query` | required | Free text, 1–200 characters. |
| `sources` | all enabled | List of source ids, e.g. `["nasa", "commons"]`. |
| `commercial_only` | `true` | Hide results whose license does not clearly allow commercial use. |
| `include_unknown` | `false` | With `commercial_only`, also show results whose commercial use is unknown (`null`). |
| `min_confidence` | `"inferred"` | Hide commercial-use claims below this confidence. Applies only when `commercial_only` is `true`. |
| `min_height` | none | Minimum frame height in pixels. |
| `min_duration_s`, `max_duration_s` | none | Duration bounds in seconds. |
| `strict_filters` | `false` | Hide results whose height or duration is unknown, instead of showing them with `unverified_filters`. |
| `limit` | `10` | Hits per page, 1–50. |
| `cursor` | none | `next_cursor` from the previous page, with the same query and filters. |

Each hit has `source`, `clip_id`, `title` (at most 120 characters), `duration_s`, `height`, `license` (`id`, `commercial_use`, `confidence`, `attribution_text`), `page_url`, `thumbnail_url`, `origin` and `unverified_filters`. The result also has:

- `next_cursor`: pass it back to get the next page. It is `null` when every source is exhausted. A page can hold fewer than `limit` hits, so keep going while `next_cursor` is not `null`.
- `warnings`: sources that failed, timed out or hit a paging limit. A failed source is a warning; it never looks like an empty result.
- `hidden`: how many results were filtered out, and why (`non_commercial`, `unknown_license`, `low_confidence`, `filtered`, `unverified`, `duplicates`).

Search never fetches per-item details, so some metadata is missing from hits (NASA search has no duration or resolution; the Internet Archive has no resolution). A missing value passes a filter and is listed in `unverified_filters`. Use `get_clip_details` for full metadata.

### `get_clip_details` and `download_clip`

Both take `source` and `clip_id` from a hit. `download_clip` also takes `rendition`: a rendition id from `get_clip_details`, or `best` (the default) or `smallest`. It returns `path`, `sidecar_path`, `bytes`, `sha256`, the concrete `rendition` id, `already_present` and the full `license`.

Errors come back as tool errors with a message written for the model, for example `Unknown source 'x'. Call list_sources to see the available sources.` All error codes are listed in [docs/architecture.md](docs/architecture.md#errors).

## CLI

The same features are available in the terminal. Every command except `serve` accepts `--json`, which prints the same structured output the MCP tools return.

```bash
# from source for now; once on PyPI: uvx openfootage --help
uvx --from git+https://github.com/o-avdieiev/openfootage openfootage --help

openfootage sources
openfootage search "apollo 11 launch" --limit 5
openfootage search "city traffic" --source commons --min-height 1080 --json
openfootage search "industrial film" --source internet_archive --include-unknown
openfootage details nasa "<clip_id>"
openfootage download nasa "<clip_id>" --rendition best --download-dir ./footage
openfootage serve      # MCP server on stdio
```

| Command | Options |
|---|---|
| `search QUERY` | `--source` (repeatable), `--all-licenses` (turns `commercial_only` off), `--include-unknown`, `--min-confidence`, `--min-height`, `--min-duration`, `--max-duration`, `--strict-filters`, `--limit`, `--cursor`, `--json` |
| `details SOURCE CLIP_ID` | `--json` |
| `download SOURCE CLIP_ID` | `--rendition`, `--download-dir`, `--max-bytes`, `--json` |
| `sources` | `--json` |
| `serve` | Runs the MCP server over stdio. |

Errors go to stderr. The exit code is 2 for a usage error (bad argument, unknown source, invalid cursor) and 1 for an upstream or download failure. `openfootage` with no command prints help.

## Configuration

Every setting is optional and comes from an environment variable. [.env.example](.env.example) lists them all. openfootage does not read `.env` files itself: set the variables in your shell, or in the `env` block of your MCP client config.

| Variable | Default | Meaning |
|---|---|---|
| `OPENFOOTAGE_DOWNLOAD_DIR` | `<your Downloads folder>/openfootage` | Where downloads are written. Never the current directory. |
| `OPENFOOTAGE_CONTACT` | none | Email or URL appended to the User-Agent sent to the archives. Recommended if you search a lot. |
| `OPENFOOTAGE_ENABLED_SOURCES` | `nasa,commons,internet_archive` | Comma-separated source ids. Replaces the defaults, e.g. `nasa,commons,loc`. |
| `OPENFOOTAGE_DISABLE_EXTERNAL_PROVIDERS` | `0` | Set to `1` to skip third-party providers installed through the `openfootage.providers` entry point. |
| `OPENFOOTAGE_PROVIDER_TIMEOUT_S` | `8` | Per-source request timeout in seconds (at most 60). |
| `OPENFOOTAGE_SEARCH_DEADLINE_S` | `20` | Overall search deadline in seconds (at most 120). Sources still running then are reported as warnings. |
| `OPENFOOTAGE_MAX_DOWNLOAD_BYTES` | `2147483648` (2 GiB) | Largest download accepted. |
| `OPENFOOTAGE_CACHE_TTL_S` | `600` | How long upstream responses stay in the in-memory cache, in seconds. |
| `OPENFOOTAGE_CACHE_MAX_BYTES` | `33554432` (32 MiB) | Size bound of the in-memory cache. |
| `OPENFOOTAGE_LOG_LEVEL` | `WARNING` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Logs go to stderr, with secrets redacted. |

## How licenses are reported

Every result carries a structured license:

- **Tri-state flags.** `commercial_use`, `derivatives_allowed`, `attribution_required` and `share_alike` are `true`, `false` or `null`. **`null` means unknown, not "allowed".** A flag is `true` or `false` only when the license text or a documented source policy says so.
- **`basis`** says where the claim comes from: `us-gov-work`, `cc-license`, `cc0`, `pd-mark`, `pd-expired`, `pd-unspecified`, `rightsstatements`, `agency-policy`, `uploader-asserted` or `unknown`.
- **`confidence`** says how far to trust it, from highest to lowest: `explicit-per-item`, `source-default`, `collection-default`, `uploader-asserted`, `inferred`, `unknown`.
- **`caveats`** name rights the license does not cover: `trademark_insignia`, `no_endorsement`, `publicity_likeness`, `third_party_content`, `contractor_made`, `music_rights`.
- **Third-party downgrade.** If a clip contains third-party or contractor material, `commercial_use` becomes `null` and confidence is capped at `inferred`, whatever the source's general policy says.
- **`attribution_text`** is a ready-made credit line: title, author, license and source for Creative Commons; a courtesy credit for public domain; a "verify before use" line for unknown licenses.
- **`hidden`** counts tell you what the filters removed, so an empty page never silently means "nothing exists".

With the default `commercial_only=true`, results with `commercial_use=false` are hidden (`hidden.non_commercial`); results with `commercial_use=null` are hidden (`hidden.unknown_license`) unless you set `include_unknown=true`; and results below `min_confidence` are hidden (`hidden.low_confidence`). Set `commercial_only=false` (CLI `--all-licenses`) to see everything, with the license fields telling you what each result allows.

**Archival Prelinger films mostly carry no license field; set `include_unknown=true` to see them and check each film yourself.** Every Prelinger item also carries the `music_rights` caveat, because soundtracks are the usual risk.

The full rules, per source, are in [docs/licensing-model.md](docs/licensing-model.md).

> **Verify licenses yourself. This is not legal advice.** openfootage reports what each archive states and applies documented, conservative rules. Archives make mistakes, uploaders can be wrong, and public-domain status differs between countries. Check the source page and the license before you publish anything.

## Downloads

- You pass `source`, `clip_id` and a rendition id (or `best`/`smallest`), never a URL. Downloads only go to HTTPS hosts on the source's allowlist, and every redirect is checked too.
- The content type and the first bytes must look like video, and the size is capped (`OPENFOOTAGE_MAX_DOWNLOAD_BYTES`, CLI `--max-bytes`). A checksum supplied by the source is verified.
- Files are named `<source>-<hash>-<title-slug>.<ext>` inside the download folder and written atomically.
- Each file gets a `<file>.license.json` sidecar (schema `openfootage.sidecar/1`) with the source, clip id, title, page URL, media URL, rendition, the full license, attribution text, retrieval time (UTC) and SHA-256. Keep it with the file as your record of where the file came from.
- Downloading the same rendition again returns the existing file with `already_present=true` and transfers nothing.

## Stability

openfootage follows SemVer from 0.1.0. During 0.x, tool names and existing parameters do not change within a minor version; new optional parameters may arrive in a patch release; renames and removals happen only in a minor release and are marked BREAKING in the release notes. `schema_version` on search results and clip details changes with any breaking change of shape.

## Trademarks and affiliation

openfootage is an independent project. It is not affiliated with, sponsored by or endorsed by NASA, the Wikimedia Foundation, the Internet Archive or the Library of Congress. Their names are used only to identify the sources openfootage searches, and this project uses none of their logos. NASA's name and insignia must not be used to suggest endorsement; the `trademark_insignia` and `no_endorsement` caveats exist for this reason.

## Privacy

- Your search queries, and the ids of clips you look up or download, are sent to the third-party archives listed above. Their privacy policies apply.
- Requests carry a User-Agent naming openfootage and its repository, plus `OPENFOOTAGE_CONTACT` if you set it. Nothing else about you is sent.
- openfootage has **no telemetry** and talks to no server of its own. Responses are cached in memory only, for the lifetime of the process.

## Contributing

Contributions are welcome, especially new sources. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/adding-a-provider.md](docs/adding-a-provider.md). Please follow the [Code of Conduct](CODE_OF_CONDUCT.md), and report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

More documentation: [architecture](docs/architecture.md), [licensing model](docs/licensing-model.md), [sources](docs/sources/README.md), [design decisions](docs/adr/0001-provider-protocol.md).

## License

[Apache License 2.0](LICENSE).
