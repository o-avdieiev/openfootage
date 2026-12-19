# Europeana fixtures

Trimmed upstream responses used by the `europeana` provider tests. Third-party metadata in these files belongs to its
authors and is not covered by the project's license.

Recorded 2026-12-19 from `https://api.europeana.eu/record/v2/` with Europeana's public demo key (used only for these
few requests; it is not a default anywhere in the code). **Every key value is replaced by `REDACTED`**, including the
`apikey` echo and the `utm_campaign` of `guid`; the `link` field (which carries `wskey=`) was dropped.

Trimming: search items keep `id`, `type`, `title`, `dcTitleLangAware`, `dcCreator`, `dcCreatorLangAware`,
`dataProvider`, `rights`, `edmIsShownBy`, `edmIsShownAt`, `edmPreview`, `year`, `guid`; the envelope keeps `apikey`,
`success`, `itemsCount`, `totalResults`, `items`. Records keep `object.about`, `type`, `aggregations[]` (`about`,
`edmRights`, `edmIsShownBy`, `edmIsShownAt`, `edmObject`, `edmDataProvider`, `webResources` unchanged),
`europeanaAggregation` (`edmPreview`, `edmLandingPage`), `organizations` and `proxies[]` (`about`, `europeanaProxy`,
`lineage`, `dcTitle`, `dcCreator`, `dctermsCreated`, `year`, `dcRights`).

Search requests use `qf=TYPE:VIDEO&media=true&reusability=open&profile=minimal`.

| File | Request | Notes |
|---|---|---|
| `search_windmill.json` | `GET search.json?query=windmill&start=1&rows=12` | Results 1, 3, 5, 10, 11 of 13: Openbeelden MP4/OGV (CC BY-SA 4.0, PDM) and one filmportal.de MP4 (PDM). |
| `search_unusable.json` | from `GET search.json?query=train&start=1&rows=100` | A `youtu.be` and a `vimeo.com` record (no direct file), a **synthetic** record without `id`, and one Openbeelden record. `totalResults` set to 4. |
| `search_empty.json` | `GET search.json?query=zzqxjvbnotaword&start=1&rows=12` | No results. |
| `record_openbeelden_cc_by_sa.json` | `GET /2051906/data_euscreenXL_https___www_openbeelden_nl_media_80868.json` | CC BY-SA 4.0; 352x288 H.264 MP4 on `www.openbeelden.nl`, 53.36 s. |
| `record_filmportal_pdm.json` | `GET /08626/1037479000000172089.json` | Messter-Woche Nr. 6 (1915), PDM; 640x480 MP4 on `www.filmportal.de`, 73 MB. |
| `record_rights_mismatch.json` | **synthetic** | `record_filmportal_pdm.json` with the media file's `webResourceEdmRights` changed to CC BY-NC-ND 4.0. |
| `error_401_key_invalid.json` | `GET search.json?wskey=<bad>&query=windmill` | HTTP 401, `code: 401_key_invalid`. |
| `error_400_deep_paging.json` | `GET search.json?query=windmill&start=1001&rows=10` | HTTP 400, `code: 400-SL` (also returned when `start + rows - 1 > 1000`). |
| `error_404_record.json` | `GET /2051906/nonexistent_xyz.json` | HTTP 404, `success: false`. |
| `error_200_success_false.json` | **synthetic** | A `success: false` body as if served with HTTP 200. |
