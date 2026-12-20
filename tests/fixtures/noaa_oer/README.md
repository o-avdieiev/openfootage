# NOAA Ocean Exploration (OneStop) fixtures

Trimmed upstream responses used by the `noaa_oer` provider tests. Third-party metadata in these files belongs to its
authors and is not covered by the project's license.

All requests went to `https://data.noaa.gov/onestop/api/search` with a project User-Agent, on 2026-12-19. Search is
`POST /search/granule` with the body
`{"queries":[{"type":"queryText","value":<q>}],"filters":[{"type":"facet","name":"projects","values":["NOAAOceanExploration"]}],"facets":false,"page":{"max":<n>,"offset":<off>},"summary":false}`.

Trimming of every granule: dropped `spatialBounding`, `stagedDate`, `checksums`, the split `begin*`/`end*` date
parts, `endDate`, `serviceLinks`, `serviceLinkProtocol`, `gcmdLocations`, `gcmdInstruments`, `isGlobal`,
`dataFormat`, `linkProtocol` (the top-level list), `minimumDepth`, `maximumDepth` and each link's `linkFunction`.

| File | Request | Trimming |
|---|---|---|
| `search_octopus.json` | `q=octopus`, `max=5`, `offset=0` | as above |
| `search_http_thumbnail.json` | `queries=[]`, `max=100`, `offset=5000`: the one granule `5a89b4b8-…` whose `thumbnail` is plain `http://oer.hpc.msstate.edu/…` | as above; other 99 granules dropped, `meta.took` kept |
| `search_empty.json` | `q=zzqqxxnotathing`, `max=5` | none |
| `details_octopus.json` | `GET /granule/10d898aa-c8f6-11e5-8a0e-5cf3fce58b90` | as above |
| `deep_paging_500.json` | body of the HTTP 500 for `q=coral`, `max=5`, `offset=10000` (also `offset=9998`) | none |
| `invalid_request_400.json` | body of the HTTP 400 for `q=*` (bare wildcard) | none |
| `not_found_500.json` | body of the HTTP 500 for `GET /granule/00000000-0000-0000-0000-000000000000` | none |

License goldens for this source live in `tests/fixtures/licenses/noaa_oer/`. Each holds a `note` (recorded record or
synthetic variant of one), the record as `input` and the expected `License`.
