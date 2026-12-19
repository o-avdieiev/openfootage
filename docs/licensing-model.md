# Licensing model

openfootage turns each archive's rights information into one `License` model. This page explains the fields, the rules in [`licenses.py`](../src/openfootage/licenses.py), and how each source is mapped.

> **Not legal advice.** These rules are conservative and documented, but they only describe what an archive states. Verify the license on the source page before you use a clip.

## The `License` model

| Field | Meaning |
|---|---|
| `id` | SPDX id where one exists (`CC-BY-4.0`, `CC-BY-SA-3.0`, `CC0-1.0`, `CC-PDDC`), otherwise `LicenseRef-openfootage-<name>` (see [ids](#license-ids)). |
| `url` | Canonical `https://` URL of the license or tool, or `null`. |
| `version` | `"2.0"`, `"3.0"`, `"4.0"`, `"3.0-IGO"`, … or `null`. |
| `basis` | Where the claim comes from ([bases](#bases)). |
| `confidence` | How far to trust the claim ([confidence](#confidence)). |
| `commercial_use`, `derivatives_allowed`, `attribution_required`, `share_alike` | `true`, `false` or `null`. `null` means **unknown**. |
| `jurisdiction_note` | For example: public domain in the United States as a US government work (17 U.S.C. §105); status elsewhere may differ. |
| `caveats` | Rights the license does not cover ([caveats](#caveats)). |
| `attribution_text` | A ready-made credit line ([attribution](#attribution-text)). |
| `alternatives` | Other licenses the item is offered under. |
| `source_statement` | The archive's own rights text, HTML stripped, at most 300 characters, kept for audit. |

Search hits carry a compact `LicenseSummary` (`id`, `commercial_use`, `confidence`) without `attribution_text`. `get_clip_details`, `download_clip` and the `.license.json` download sidecar carry the full model, `attribution_text` included.

## Rules

1. **Unknown stays unknown.** A flag is `true` or `false` only when the license text or a documented source policy says so. Nothing defaults to permissive.
2. **Flags come from the license id.** CC BY allows commercial use and derivatives and requires attribution; `NC` sets `commercial_use=false`; `ND` sets `derivatives_allowed=false`; `SA` sets `share_alike=true`. CC0, the Public Domain Mark, the CC public domain dedication, US government works and public-domain bases allow commercial use and derivatives and need no attribution. The two rights-statement ids allow commercial use and derivatives, with attribution and share-alike unknown. Every other id, and the `unknown` basis, gives four `null` flags.
3. **Third-party downgrade.** If `caveats` contains `third_party_content` or `contractor_made`, `commercial_use` becomes `null` and `confidence` is capped at `inferred`, whatever the basis says. This rule stops "it is on a government site" from being read as "it is public domain".
4. **Alternatives.** When a source reports several licenses, the most permissive one becomes the primary (commercial use first, then no share-alike, then no attribution) and the others go into `alternatives`.
5. **Jurisdiction ports** of CC licenses (`.../by/3.0/de/`) map to the id of the unported license, because their flags are the same.
6. **URLs** are normalised to `https://`. Malformed CC URLs seen in the wild (such as `licenses/publicdomain/zero/1.0`) are recognised.

## Bases

| Basis | Meaning |
|---|---|
| `us-gov-work` | Made by a US federal employee as part of their job; public domain in the US under 17 U.S.C. §105. |
| `cc-license` | A Creative Commons license (BY, BY-SA, BY-NC, …). |
| `cc0` | The CC0 public domain dedication. |
| `pd-mark` | The Creative Commons Public Domain Mark. |
| `pd-expired` | Public domain because copyright expired (for example Commons `PD-old` tags). |
| `pd-unspecified` | Marked public domain without a stated reason. |
| `rightsstatements` | A [rightsstatements.org](https://rightsstatements.org) statement or a comparable "no known restrictions" statement. |
| `agency-policy` | An agency's media policy rather than copyright law (for example JPL material on NASA's site). |
| `uploader-asserted` | A claim made by whoever uploaded the item. |
| `unknown` | No usable rights information. |

## Confidence

From highest to lowest:

1. `explicit-per-item`: the item itself carries a specific, reviewed license.
2. `source-default`: the source has a documented policy that covers all its items.
3. `collection-default`: a collection-level rule applies (for example a government identifier prefix).
4. `uploader-asserted`: the uploader states the license.
5. `inferred`: openfootage derives the license from indirect signals, or a downgrade capped it.
6. `unknown`: nothing to go on.

**Why Commons is `explicit-per-item` and Internet Archive `licenseurl` is `uploader-asserted`.** On Wikimedia Commons every file carries its own license template, which the community reviews and which deletion processes enforce. On the Internet Archive, `licenseurl` is a free field set by the uploader with no review; the same CC0 URL appears on C-SPAN programmes that the uploader had no right to dedicate. Same kind of field, different trust.

### `min_confidence`

`search_footage` hides commercial-use claims below `min_confidence` (default `inferred`, so only `unknown` is excluded). The parameter qualifies the commercial-use claim, so it applies only when `commercial_only=true`; with `commercial_only=false` it is ignored. Raise it, for example to `explicit-per-item`, when you want only per-item licenses.

### Filtering table

| `commercial_use` | `commercial_only=true` (default) | `commercial_only=false` |
|---|---|---|
| `true` | shown if `confidence` ≥ `min_confidence`, else hidden (`hidden.low_confidence`) | shown |
| `false` | hidden (`hidden.non_commercial`) | shown |
| `null` | hidden (`hidden.unknown_license`), unless `include_unknown=true` | shown |

## Caveats

| Caveat | Meaning | Downgrades |
|---|---|---|
| `trademark_insignia` | Logos, insignia or trademarks may appear; trademark law still applies. | no |
| `no_endorsement` | The source must not be presented as endorsing your work. | no |
| `publicity_likeness` | Identifiable people may appear; publicity and privacy rights still apply. | no |
| `third_party_content` | The item contains material the source does not own. | **yes** |
| `contractor_made` | Made by a contractor (for example JPL/Caltech), not by government employees. | **yes** |
| `music_rights` | The soundtrack may carry separate rights. | no |

## License ids

| id | Used for | Flags (commercial, derivatives, attribution, share-alike) |
|---|---|---|
| `CC-BY-*`, `CC-BY-SA-*`, `CC-BY-NC-*`, `CC-BY-ND-*`, … | Creative Commons licenses (`-IGO` suffix for IGO versions) | from the id |
| `CC0-1.0` | CC0 dedication | true, true, false, false |
| `CC-PDDC` | CC public domain dedication (deprecated tool) | true, true, false, false |
| `LicenseRef-openfootage-pd-mark` | Public Domain Mark 1.0 | true, true, false, false |
| `LicenseRef-openfootage-us-gov-pd` | US government work | true, true, false, false |
| `LicenseRef-openfootage-pd-unspecified` | Public domain, reason unspecified or expired | true, true, false, false |
| `LicenseRef-openfootage-rs-noc-us` | rightsstatements.org No Copyright – United States | true, true, null, null |
| `LicenseRef-openfootage-no-known-restrictions` | "No known restrictions on publication" | true, true, null, null |
| `LicenseRef-openfootage-unknown` | No usable rights information | null, null, null, null |

The third-party downgrade can turn `commercial_use` into `null` on any of these.

## Attribution text

- **Creative Commons** (TASL): `"<Title>" by <Author> is licensed under <license> (<license URL>). Source: <page URL>`. Without a known author ` by <Author>` is left out; without a license URL, ` (<license URL>)` is.
- **Public domain and US government works**: a courtesy credit, `"<Title>" — courtesy <Author>, via <Source> (<license>). Source: <page URL>`, with `attribution_required=false`. When the author is the source itself, `via <Source>` is left out, as in `"<Title>" — courtesy NASA (public domain, US government work). Source: <page URL>`.
- **Unknown**: `"<Title>" — <Source>, <page URL> (license unknown; verify before use)`

## Per-source mapping

Each source page in [docs/sources](sources/README.md) has the detailed rules and the fixtures they were tuned on.

| Source | Basis and confidence | Caveats and downgrades |
|---|---|---|
| NASA Image and Video Library | `us-gov-work`, `source-default` | Always `trademark_insignia`, `no_endorsement`, `publicity_likeness`. JPL items → basis `agency-policy` plus `contractor_made`. A credit naming an organisation on a curated non-NASA list (ESA, JAXA, SpaceX, Boeing, Getty, AP, Reuters, …) → `third_party_content`; Caltech/JPL → `contractor_made`. Person names, as in `NASA/Bill Ingalls`, count as NASA. |
| Wikimedia Commons | From the file's `License`, `LicenseUrl` or `LicenseShortName` metadata; `explicit-per-item`. `pd-usgov*` → `us-gov-work`; `pd-old*`/`pd-art*` → `pd-expired`. | `NonFree=true` → unknown. `Restrictions`: `trademarked` → `trademark_insignia`, `personality` → `publicity_likeness`. |
| Internet Archive (Prelinger, FedFlix, usgovfilms and nasa collections only) | `licenseurl` → its license, `uploader-asserted`. Otherwise `possible-copyright-status` `NOT_IN_COPYRIGHT` → `pd-unspecified`, or rightsstatements NoC-US → `rs-noc-us`, both `uploader-asserted`; `rights: Public Domain` → `pd-unspecified`, `uploader-asserted`. In FedFlix/usgovfilms, `gov.*`/`govntis.*` identifiers → `us-gov-work`, `collection-default`; a creator matching an anchored federal pattern (`United States.`, `U.S. Department of …`, `U.S. Congress`, `National Archives`, or a curated agency name) → `us-gov-work`, `inferred`. NASA-created items in `nasa` → `us-gov-work`, `collection-default`. | FedFlix/usgovfilms items with neither signal, and all `org.c-span.*` items → `third_party_content`. Every Prelinger item → `music_rights`. Items with no rights field stay unknown; **most archival Prelinger films are in this group, so search them with `include_unknown=true` and check each film yourself.** |
| Library of Congress (off by default) | Search results have no rights field → unknown. In details, "No known restrictions on publication" → `no-known-restrictions`, `rightsstatements`, `inferred`. | Anything else → unknown. View-only items have no renditions. |

## Provider checklist

A provider maps rights with the helpers in `licenses.py` (`from_cc_url`, `from_commons_code`, `build_license`, `unknown_license`, `strip_html`) and never sets flags by hand. The contract suite checks that every license's flags agree with `flags_for`, that the downgrade has been applied, and that `attribution_text` is not empty. Per-source license goldens live in `tests/fixtures/licenses/<source>/`.
