# Test fixtures

Recorded, trimmed responses from the upstream APIs, used by the offline test suite through respx. Tests never touch the network; live checks are in `tests/live/` and run with `uv run pytest -m live`.

| Folder | Contents |
|---|---|
| `<source>/` | Search, details and error responses for one provider. Its `README.md` lists, for each file, the request, the retrieval date and how it was trimmed. |
| `licenses/common/` | Cross-source license goldens for `licenses.py`. |
| `licenses/<source>/` | License goldens for one provider: an input record and the expected `License`. |

## Rules

- Record a response once from the live API, then trim it to the fields the provider reads. Never invent fields the API does not return; build synthetic edge cases by editing a recorded response, and say so in the folder's README.
- Remove anything that identifies the person who recorded it (cookies, contact details in echoed headers, API keys).
- Keep files small. Prefer a few representative items over a full page.
- When an upstream format changes, re-record rather than patch, and update the date.

## Third-party content

The metadata in these files (titles, descriptions, credits, rights statements) comes from the archives and their contributors, and belongs to its authors. Some of it is licensed under Creative Commons licenses such as CC BY-SA (for example Wikimedia Commons file descriptions). It is included only as test data, and it is **not** covered by this project's Apache-2.0 license.
