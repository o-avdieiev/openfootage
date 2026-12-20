# NOAA Ocean Exploration video (`noaa_oer`)

Status: implemented (v0.2). Enabled by default. No API key.

ROV dive segments and highlight clips from NOAA Ocean Exploration expeditions (mostly NOAA Ship *Okeanos Explorer*,
2010 onwards), searched through NOAA's OneStop catalogue. 112,060 granules carried the `NOAAOceanExploration` project
facet on 2026-12-19.

## Terms of use

- NOAA Ocean Exploration media kit: <https://oceanexplorer.noaa.gov/about/media-kit/> (the `terms_url`; checked
  2026-12-19). It states that all video on the NCEI video portal is in the public domain and should be credited to
  NOAA Ocean Exploration, and that the "limited number" of copyrighted items say "copyright" in their caption and
  need additional permissions.
- NOAA may not be presented as endorsing a product: every clip carries the `no_endorsement` caveat.

## Rate limits and politeness

- OneStop publishes no rate limit and takes no key. openfootage sends one request at a time, at least 0.5 s apart.
- Deep paging: verified live on 2026-12-19, OneStop answers HTTP 200 while `offset + max` is at most 10,000
  (`offset=9900&max=100`, `offset=9995&max=5`) and **HTTP 500** past it (`offset=10000`, `offset=9998&max=5`). HTTP 500
  is not retried, and the provider never sends such a request: it clamps `max` to `10,000 - offset` and reports
  `deep_paging_limit` for an offset of 10,000 or more.

## Search mapping

- `POST https://data.noaa.gov/onestop/api/search/search/granule` with the JSON body
  `{"queries":[{"type":"queryText","value":<q>}],"filters":[{"type":"facet","name":"projects","values":["NOAAOceanExploration"]}],"facets":false,"page":{"max":<size>,"offset":<offset>},"summary":false}`
  (sent through `HttpClient.post_json`; the cache key includes a digest of the body). There is no GET search
  (HTTP 400 "Required request body is missing").
- `queryText` is a Lucene query string: a bare `*` is HTTP 400 and `title:octopus` is a field query. The provider
  escapes every Lucene special character (`+ - & | ! ( ) { } [ ] ^ " ~ * ? : \ /`), so user input is plain words;
  words are ANDed (`octopus squid`: 131 hits, `octopus`: 889).
- A body without a `data` list is treated as an error, retried and never cached. HTTP 400 (invalid request) is an
  upstream error.
- `total` = `meta.total`. A page is exhausted when it is shorter than `max` or reaches `total`.
- Clip: `clip_id` = the granule `id` (a lowercase UUID; ids are lower-cased before validation), `title` (falls back
  to `fileIdentifier`), `description` (at most 500 characters), `duration_s` from the title (`... for 227 seconds`,
  the only duration OneStop carries), `height` from the MP4 entry of `dataFormats` (`MP4 WRAPPED/.MP4, CODEC=H.264,
  360P, 1.5MBPS` → 360; width unknown), `date` = `beginDate[:10]`, `creator` = `NOAA Ocean Exploration`,
  `thumbnail_url` = `thumbnail` when it is HTTPS (some are plain `http://oer.hpc.msstate.edu/...` dive-track images
  and are dropped; highlight clips have none), `page_url` = `https://data.noaa.gov/onestop/granules/details/<id>`
  (OneStop's single-page app; 200).
- Granules with an unsafe or missing id or the wrong shape become unusable placeholder clips (never dropped); a
  granule without a direct MP4 link becomes a clip with `unusable_reason`.

## License mapping

- Default: id `LicenseRef-openfootage-us-gov-pd`, basis `us-gov-work`, confidence `source-default`, caveat
  `no_endorsement`, `jurisdiction_note` = the US government work note, credit `courtesy NOAA Ocean Exploration`.
- Restrictive evidence always wins over that default:
  - `parentIdentifier` not starting with `gov.noaa.ncei.oer` (a collection other than an OER cruise) → caveat
    `third_party_content`, which switches the id to `gov-hosted` (basis `agency-policy`, attribution required,
    commercial use unknown, confidence capped at `inferred`).
  - a `courtesy (of) ...` credit in the description that names any party other than NOAA → `third_party_content` as
    above, and the credit names that party (`courtesy Ocean Exploration Trust, via NOAA Ocean Exploration`). The
    credit is split into parties on `/ , ; & +` and "and"/"with"/"via"; every party must name NOAA (or OER, NCEI,
    Okeanos Explorer, National Marine Sanctuaries, BOEM, USGS), so a shared credit such as "NOAA Ocean Exploration and
    Ocean Exploration Trust" is partner footage. Only an expedition label after the first party, recognised by its
    year ("NOAA Ocean Exploration, Gulf of Mexico 2014"), is not a party; "Office of Ocean Exploration and Research"
    is kept whole.
  - a copyright notice (`©`, `(c) <year>`, "copyright" not negated) in the title or description → unknown licence,
    per the media kit.
- The plan named `internalParentIdentifier` as well, but live it is always an internal UUID, so only
  `parentIdentifier` is checked. Every granule sampled live (octopus, Nautilus, an offset-5000 page of the whole
  project; about 300 records) has an OER cruise parent and no courtesy or copyright text, so in practice nearly every
  clip maps to the default; the downgrade rules are covered by synthetic goldens.
- `citeAsStatements` ("Cite this video data segment by using the citation from the cruise ...") is a citation
  instruction, not a rights statement, and is not used.

## Details and renditions

- `GET https://data.noaa.gov/onestop/api/search/granule/<id>` → `{"data": [granule]}`. A granule with a different id
  or without the `NOAAOceanExploration` project in `gcmdProjects` → `clip_not_found`; 404 → `clip_not_found`.
  Verified live: an **unknown id answers HTTP 500**, which an outage also does, so a 500 stays `upstream_error`.
- Rendition: the one `links[]` entry with `linkProtocol == "HTTP"` and an `.mp4` path on an allowlisted host →
  id `360p`, container `mp4`, height from `dataFormats`. Hosts: `data.nodc.noaa.gov` (301 to the same path under
  `www.ncei.noaa.gov/data/oceans/`, verified) and `www.ncei.noaa.gov`; both are covered by the allowlist
  `ncei.noaa.gov`, `nodc.noaa.gov`. `best` and `smallest` both resolve to `360p`.
- The 1080i Apple ProRes 422 master (`linkName` `*.mov`, `linkUrl` `https://www.nodc.noaa.gov/oer/video/?oerkey=...`)
  is a portal page where the file is ordered, not a download, and is ignored.

## Verification items (2026-12-19)

| Item | Status |
|---|---|
| POST-only search, body shape, `meta.total` | verified live. |
| Deep-paging cap | verified: `offset + max` ≤ 10,000; past it HTTP 500 (not retried; never requested). |
| Details of an unknown id | verified: HTTP 500 with an `errors` body, so it is reported as `upstream_error`. |
| Download host redirect | verified: `data.nodc.noaa.gov` 301 → `www.ncei.noaa.gov`, then 200. |
| Rendition height | from `dataFormats` (360P on every sampled granule); width not published. |
| Partner collections | rule implemented, but no non-OER parent was seen in ~300 sampled granules. |
