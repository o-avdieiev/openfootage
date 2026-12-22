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

## Image lane (v0.3)

Recorded 2026-12-19 with the maintainer's personal key (scrubbed: `apikey` is `REDACTED`, `guid` `utm_campaign` is
`REDACTED`, `link` dropped; a `git grep` for the key value returns nothing). Requests use
`qf=TYPE:IMAGE&media=true&reusability=open&profile=minimal`.

| File | Request | Notes |
|---|---|---|
| `search_images_lighthouse.json` | items 1, 2, 8, 13, 17, 19, 28 of `query=lighthouse&rows=30` and item 20 of `query=windmill&rows=30` | Commons-community duplicate, `register.muinas.ee` (http, not allowed), Fotothek (http → https), `www.muis.ee` (403), `iip-thumb.smk.dk`, two DigitaltMuseum images, one Albertina image. `totalResults` 2570. |
| `search_images_empty.json` | `query=zzqxjvbnotaword` | No results. |
| `record_image_fotothek_by_sa.json` | `GET /188/item_7ED26GS5XHRLG7DZ4HT5G5OHORZHHXSQ.json` | CC BY-SA 4.0, 1600x1598 JPEG on `http://fotothek.slub-dresden.de`. |
| `record_image_dimu_pdm.json` | `GET /916121/S_OLM_photo_OLM_91_102_5928.json` | PDM, two `mm.dimu.org` sizes both reported as 540x550. |
| `record_image_albertina_pdm.json` | `GET /15508/https___id_kulturpool_at_747edaa0_…_cho.json` | PDM, 3634x4398 JPEG at an extensionless dispatcher URL. |

Licence golden: `tests/fixtures/licenses/europeana/image_cc_by_sa_4_fotothek.json`.
