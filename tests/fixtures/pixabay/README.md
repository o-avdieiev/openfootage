# Pixabay fixtures

Trimmed upstream responses used by the `pixabay` provider tests. Third-party metadata in these files belongs to its
authors and is not covered by the project's license.

All requests went to `https://pixabay.com/api/videos/` (videos) or `https://pixabay.com/api/` (images) on 2026-12-19
with a real API key, which is replaced by
`REDACTED` wherever it appeared (it appears in no body). Each JSON file had the `views`, `downloads`, `likes`,
`comments` and `userImageURL` fields (and, for images, `collections`) of every hit removed; nothing else was changed.
The image `pixabay.com/get/…` URLs are temporary and have expired; they are kept as recorded.

| File | Request | Notes |
|---|---|---|
| `search_ocean_waves.json` | `?key=REDACTED&q=ocean+waves&page=1&per_page=3&safesearch=true` | HTTP 200 |
| `search_empty.json` | `?key=REDACTED&q=zzqqxxnotathingq&page=1&per_page=3&safesearch=true` | HTTP 200 |
| `details_4006.json` | `?key=REDACTED&id=4006` | HTTP 200 |
| `error_400_bad_key.txt` | `?key=<invalid key>&q=ocean&per_page=3` | HTTP 400, `text/plain` |
| `error_400_page_out_of_range.txt` | `?key=REDACTED&q=ocean&page=12&per_page=50` | HTTP 400, `text/html` |
| `error_404_no_video.txt` | `?key=REDACTED&id=999999999` | HTTP 404, `text/html` |
| `search_lighthouse_images.json` | images: `?key=REDACTED&q=lighthouse&page=1&per_page=3&safesearch=true` | HTTP 200, three photos |
| `search_lighthouse_vectors.json` | images: `?key=REDACTED&q=lighthouse&image_type=vector&page=1&per_page=3&safesearch=true` | HTTP 200; PNG renders, two hits `isAiGenerated: true` |
| `image_details_2372461.json` | images: `?key=REDACTED&id=2372461` | HTTP 200 |
| `error_400_no_image.txt` | images: `?key=REDACTED&id=999999999` | HTTP 400, `text/html` |

License goldens for this source live in `tests/fixtures/licenses/pixabay/`. Each holds a `note` (recorded record or
synthetic variant of one), the record as `input` and the expected `License`.
