# Licensing model

openfootage turns each archive's rights information into one `License` model. This page explains the fields, the rules in [`licenses.py`](../src/openfootage/licenses.py), and how each source is mapped.

> **Not legal advice.** These rules are conservative and documented, but they only describe what an archive states. Verify the license on the source page before you use a clip.

**Media types.** Licences are per item for still images exactly as for video: the same ids, bases, confidence levels, caveats and rules apply to both, and a provider that serves both maps them with the same code. Dedupe never merges a video with an image; between two copies of the same image (same source and id, or the same landing page in two sources; a similar title is not enough) the higher confidence survives, so a reviewed per-item licence beats an aggregator's copy.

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

Search hits carry a compact `LicenseSummary` (`id`, `commercial_use`, `confidence` and the sorted `caveats`, so a model sees `music_rights` or `trademark_insignia` without a details call) without `attribution_text`. `get_clip_details`, `download_clip` and the `.license.json` download sidecar carry the full model, `attribution_text` included.

## Rules

1. **Unknown stays unknown.** A flag is `true` or `false` only when the license text or a documented source policy says so. Nothing defaults to permissive.
2. **Flags come from the license id.** CC BY allows commercial use and derivatives and requires attribution; `NC` sets `commercial_use=false`; `ND` sets `derivatives_allowed=false`; `SA` sets `share_alike=true`. CC0, the Public Domain Mark, the CC public domain dedication, US government works and public-domain bases allow commercial use and derivatives and need no attribution. The two rights-statement ids allow commercial use and derivatives, with attribution and share-alike unknown. The platform-licence ids `pexels-license` and `pixabay-content-license` allow commercial use and derivatives with no attribution required and no share-alike; `coverr-license` and `unsplash-license` are the same except that attribution is required (Coverr's free API tier needs one credit link per post; Unsplash's API guidelines require a credit to the photographer and Unsplash). Their site-specific limits are carried as caveats and the `source_statement`. A constant platform licence is used only where the source has one documented licence for every item, and an item's own restrictive flag (premium, sponsored, copyright notice) still makes it unknown. Where a source has a premium tier (Coverr, Unsplash), the item must be explicitly marked as free; a missing flag gives unknown and no files. The two credit-only ids (`gov-hosted`, `nasa-media-guidelines`) require attribution and leave commercial use, derivatives and share-alike `null`. Every other id, and the `unknown` basis, gives four `null` flags.
3. **Third-party downgrade.** If `caveats` contains `third_party_content` or `contractor_made`, `commercial_use` becomes `null` and `confidence` is capped at `inferred`, whatever the basis says. This rule stops "it is on a government site" from being read as "it is public domain". A downgraded `us-gov-pd` claim becomes `LicenseRef-openfootage-gov-hosted` (basis `agency-policy`), so neither the id, the flags nor the attribution text still claim a US government work, and a downgraded public-domain claim's attribution text never says "public domain".
4. **Restrictive signals win.** A clip only becomes commercially usable, or gains confidence, on positive evidence. An item's own restrictive statement (an NC or ND licence, an in-copyright or not-evaluated rights statement, a copyright notice) always wins over a government default inferred from a collection, identifier or creator, and a creator list counts as federal only if every creator is federal.
5. **Alternatives.** When a source reports several licenses, the most permissive one becomes the primary (commercial use first, then no share-alike, then no attribution) and the others go into `alternatives`. Caveats belong to the material, so every alternative carries the primary's caveats and the same downgrade; an alternative can never undo it.
6. **Jurisdiction ports** of CC licenses (`.../by/3.0/de/`) map to the id of the unported license, because their flags are the same.
7. **URLs** are normalised to `https://`. Malformed CC URLs seen in the wild (such as `licenses/publicdomain/zero/1.0`) are recognised.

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
| `platform-license` | A stock site's own licence that covers every upload (Pexels License, Pixabay Content License, Unsplash License, Coverr License). |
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
| `ai_generated` | The source flags the item as made with generative AI. A disclosure, not a rights limit; such items are hidden unless `exclude_ai_generated=false` (counted as `hidden.filtered`). | no |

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
| `LicenseRef-openfootage-pexels-license` | [Pexels License](https://www.pexels.com/license/) (basis `platform-license`) | true, true, false, false |
| `LicenseRef-openfootage-pixabay-content-license` | [Pixabay Content License](https://pixabay.com/service/license-summary/) (basis `platform-license`) | true, true, false, false |
| `LicenseRef-openfootage-unsplash-license` | [Unsplash License](https://unsplash.com/license) (basis `platform-license`); attribution because the API guidelines require it | true, true, true, false |
| `LicenseRef-openfootage-coverr-license` | [Coverr License](https://coverr.co/license) (basis `platform-license`); attribution because the free API tier requires a credit link per post | true, true, true, false |
| `LicenseRef-openfootage-nasa-media-guidelines` | NASA-hosted material made by JPL/Caltech, a contractor or a partner: NASA's media guidelines, not a US government work | null, null, true, null |
| `LicenseRef-openfootage-gov-hosted` | A US government claim downgraded by a third-party or contractor caveat | null, null, true, null |
| `LicenseRef-openfootage-unknown` | No usable rights information | null, null, null, null |

The third-party downgrade can turn `commercial_use` into `null` on any of these.

## Attribution text

- **Creative Commons** (TASL): `"<Title>" by <Author> is licensed under <license> (<license URL>). Source: <page URL>`. Without a known author ` by <Author>` is left out; without a license URL, ` (<license URL>)` is.
- **Public domain and US government works**: a courtesy credit, `"<Title>" — courtesy <Author>, via <Source> (<license>). Source: <page URL>`, with `attribution_required=false`. When the author is the source itself, `via <Source>` is left out, as in `"<Title>" — courtesy NASA (public domain, US government work). Source: <page URL>`.
- **Platform licences** (Pexels, Pixabay): the courtesy form with `attribution_required=false`, crediting the uploader, as in `"<Title>" — courtesy <user>, via Pexels (Pexels License). Source: <page URL>`; without a user, `"<Title>" — courtesy Pexels (Pexels License). Source: <page URL>`.
- **Unsplash**: `"<Title>" — photo by <user> on Unsplash (Unsplash License). Source: <page URL>`; without a user, `"<Title>" — photo on Unsplash (Unsplash License). Source: <page URL>`; both with `attribution_required=true`.
- **Coverr**: `"<Title>" — video by Coverr (https://coverr.co) (Coverr License). Source: <page URL>` with `attribution_required=true`.
- **Credit-only ids** (`nasa-media-guidelines`, `gov-hosted`): the same courtesy form with `attribution_required=true`, for example `"<Title>" — courtesy NASA/JPL-Caltech, via NASA (NASA media guidelines; not confirmed as a US government work). Source: <page URL>`.
- **Downgraded public-domain claims** (CC0, PD Mark, `pd-unspecified` with a third-party caveat): the license name is replaced by `rights unconfirmed: may contain third-party material; verify before use`.
- **Unknown**: `"<Title>" — <Source>, <page URL> (license unknown; verify before use)`

## Per-source mapping

Each source page in [docs/sources](sources/README.md) has the detailed rules and the fixtures they were tuned on.

| id | Source | Basis and confidence | Caveats and downgrades |
|---|---|---|---|
| `nasa` | NASA Image and Video Library | `us-gov-work`, `source-default` | Always `trademark_insignia`, `no_endorsement`, `publicity_likeness`. JPL items → `contractor_made`. A credit (`Credit:` line, `courtesy of …`, creator fields) naming an organisation on the curated `NON_GOV_ORGS` list in `licenses.py` (ESA, JAXA, STScI, ULA, SpaceX, Boeing, Getty, AP, Reuters, …) or a copyright or restriction notice in the description → `third_party_content`. Every metadata rights field is read in full: anything but NASA's own guidelines pointer, a NASA credit or "public domain" → `third_party_content` (for video, the pointer must stand alone); Caltech/JPL → `contractor_made`. Either one switches the id to `nasa-media-guidelines` (basis `agency-policy`, attribution required). Person names next to NASA, as in `NASA/Bill Ingalls`, count as NASA. If the metadata file cannot be read, details report `inferred` and say so. |
| `commons` | Wikimedia Commons | From the file's `License`, `LicenseUrl` or `LicenseShortName` metadata; `explicit-per-item`. `pd-usgov*` → `us-gov-work`; `pd-old*`/`pd-art*` → `pd-expired`. | `NonFree=true` → unknown. `Restrictions`: `trademarked`/`insignia` → `trademark_insignia`, `personality` → `publicity_likeness`; a `pd-textlogo` licence → `trademark_insignia`. |
| `internet_archive` | Internet Archive (Prelinger, FedFlix, usgovfilms and nasa collections only) | `licenseurl` → its license, `uploader-asserted`. Otherwise `possible-copyright-status` `NOT_IN_COPYRIGHT` → `pd-unspecified`, or rightsstatements NoC-US → `rs-noc-us`, both `uploader-asserted`; `rights: Public Domain` → `pd-unspecified`, `uploader-asserted`. In FedFlix/usgovfilms, `gov.*`/`govntis.*` identifiers → `us-gov-work`, `collection-default`; creators that **all** match an anchored federal pattern (`United States.`, `U.S. Department of …`, `U.S. Congress`, `National Archives`, or a curated agency name, with no second party such as `NASA, Lockheed Martin`) → `us-gov-work`, `inferred`. NASA-created items in `nasa` (every creator NASA or federal) → `us-gov-work`, `collection-default`. A government signal never replaces the item's own restrictive statement (NC/ND licence, `InC*`/`CNE`/other non-NoC-US rights statement, copyright notice in `rights`). | FedFlix/usgovfilms items with neither signal, mixed federal and non-federal creators, and all `org.c-span.*` items → `third_party_content`. Partner or contractor creators (shared credit list) → `third_party_content`/`contractor_made`; in `nasa` the id becomes `nasa-media-guidelines`, elsewhere `gov-hosted`. Every Prelinger item → `music_rights`. Items with no rights field stay unknown; **most archival Prelinger films are in this group, so search them with `include_unknown=true` and check each film yourself.** |
| `pexels` | Pexels (key) | `pexels-license`, `platform-license`, `source-default`. | Always `publicity_likeness`, `trademark_insignia`, `no_endorsement`; the `source_statement` names the Pexels License limits (no sale of unaltered copies, no identifiable people in a bad light, no implied endorsement). |
| `pixabay` | Pixabay (key) | `pixabay-content-license`, `platform-license`, `source-default`. | Always `publicity_likeness`, `trademark_insignia`, `no_endorsement`; the `source_statement` names the Pixabay Content License limits (no standalone redistribution or sale, no trademark use on goods, no deceptive or offensive use of depicted people). `isAiGenerated` → `ai_generated`. |
| `noaa_oer` | NOAA Ocean Exploration | `us-gov-pd`, `us-gov-work`, `source-default` (NOAA Ocean Exploration states its portal video is public domain). | Always `no_endorsement`. A `parentIdentifier` outside `gov.noaa.ncei.oer` (partner collection) or a `courtesy (of) …` credit naming any party other than NOAA/federal ocean agencies (every party of a shared credit must be federal; an expedition label with a year is not a party) → `third_party_content` → `gov-hosted`, crediting the partner. A copyright notice in the title or description → unknown. |
| `europeana` | Europeana (key) | Per-record `edm:rights` URIs, `explicit-per-item`: CC0 → `cc0`, PDM → `pd-mark`, CC BY/BY-SA/BY-NC/BY-ND → `cc-license` with flags from the id. rightsstatements.org (InC, NoC-NC, NoC-US, CNE, …), Europeana's legacy rights pages and anything else → unknown. | Several URIs: an NC/ND licence is kept even next to an unrecognised URI; otherwise any unrecognised URI → unknown, else the most restrictive wins; `source_statement` lists all URIs. Records whose media is not a direct file on an allowlisted host (YouTube, Vimeo, other sites) are unusable. |
| `nara` | US National Archives (key) | `Unrestricted` use status with no `specificUseRestrictions` and no copyright notice in the note or title → `no-known-restrictions`, `agency-policy`, `inferred`. Never `us-gov-pd`, whatever the creator. | `no_endorsement`, `music_rights`; jurisdiction note that NARA does not confirm copyright status. Any other status (`Restricted - Partly/Fully/Possibly`, empty), any specific restriction, a copyright notice or no `useRestriction` → unknown. |
| `dvids` | DVIDS (key) | No rights field in the API: `us-gov-pd`, `us-gov-work`, `inferred`. | Always `trademark_insignia`, `no_endorsement`, `publicity_likeness`; DoW non-endorsement statement. `credit_caveats` on credits, `unit_name` and courtesy segments; a courtesy part that is not recognisably US government (company or institution words, "Courtesy photo"), or any credit, unit or courtesy part naming an allied, foreign or multinational body (Royal…, Japan Self-Defense Force, NATO, …) → `third_party_content` → `gov-hosted`, crediting that party. A copyright notice in the title or descriptions → unknown. |
| `loc` | Library of Congress (off by default) | Search results have no rights field → unknown. In details, when the whole rights text is a recorded "No known restrictions" statement plus recorded boilerplate (exact allowlist) → `no-known-restrictions`, `rightsstatements`, `inferred`. | A qualifying sentence, a contradicting advisory or anything unrecognised → unknown. View-only items have no renditions. |
| `openverse` | Openverse (two credentials; images) | CC code, version and URL must agree → that licence, `cc0` or `pd-mark`; `collection-default` for institutional sources, `uploader-asserted` for the rest (Flickr, …). | `sampling+`, an unknown code or a contradicting URL → unknown. NC/ND kept restrictive. |
| `unsplash` | Unsplash (key; images) | `unsplash-license`, `platform-license`, `source-default`, only with an explicit `premium: false` or `plus: false` and a file on `images.unsplash.com`. | Always `publicity_likeness`, `trademark_insignia`, `no_endorsement`; attribution required by the API guidelines. Premium or unmarked → unknown, no files. |
| `smithsonian` | Smithsonian Open Access (key; images) | `cc0`, `explicit-per-item`, when the record, the chosen image and every rights statement say CC0. | Anything else, or a copyright notice in the rights, notes or credit line → unknown. |
| `aic` | Art Institute of Chicago (images) | `cc0`, `explicit-per-item`, for `is_public_domain: true` without a copyright notice. | Anything else → unknown. |
| `cleveland` | Cleveland Museum of Art (images) | `cc0`, `explicit-per-item`, for `share_license_status: CC0` without a copyright statement. | Anything else → unknown. Some modern works are marked CC0 by the museum; check them in your own jurisdiction. |
| `wellcome` | Wellcome Collection (images) | `pdm` → `pd-mark`, `cc-0` → `cc0`, `cc-by*` → `cc-license` when the URL agrees; `explicit-per-item`. | Every location must be readable and agree; in-copyright, OGL, conflicting or unreadable → unknown. NC/ND kept restrictive. |
| `coverr` | Coverr (key) | `coverr-license`, `platform-license`, `source-default`, only with an explicit `is_premium: false` and no sponsored or partner flag. | Always `publicity_likeness`, `trademark_insignia`, `no_endorsement`; attribution required; `is_ai_generated` → `ai_generated`. Premium, sponsored or unmarked → unknown, no files. |

Sources that serve both videos and still images apply the same rules to both, except where a row says otherwise.

## Provider checklist

A provider maps rights with the helpers in `licenses.py` (`from_cc_url`, `from_commons_code`, `build_license`, `unknown_license`, `strip_html`) and never sets flags by hand. The contract suite checks that every license's flags agree with `flags_for`, that the downgrade has been applied, and that `attribution_text` is not empty. Per-source license goldens live in `tests/fixtures/licenses/<source>/`.
