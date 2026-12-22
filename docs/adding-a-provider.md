# Adding a provider

A new built-in source is **one module that exports `PROVIDER`, fixtures and a test module**; no shared file changes. A third-party source can also ship as its own package through a Python entry point. Either way, it must pass the shared contract suite.

Before you write code, open a [new source request](https://github.com/o-avdieiev/openfootage/issues/new?template=new-source.yml) so we can agree on the license mapping. The license mapping is the part reviewers look at hardest.

## What a source must offer

- A public search API that returns video items, still images or both, with a documented way to page through results.
- Per-item or documented per-source rights information. Sources with no rights information at all can still be added, but default off (like `loc`).
- Media served over HTTPS from a small, stable set of hosts.
- Terms of use that allow automated search. Quote the rate limits in the source page.

### Sources with an API key

- Set `ProviderInfo.requires_key` to the environment variable, `OPENFOOTAGE_<ID>_API_KEY` for a built-in source. The settings for the planned v0.3 sources already exist (`OPENFOOTAGE_UNSPLASH_API_KEY`, `OPENFOOTAGE_COVERR_API_KEY`, `OPENFOOTAGE_SMITHSONIAN_API_KEY`, `OPENFOOTAGE_OPENVERSE_CLIENT_ID` and `OPENFOOTAGE_OPENVERSE_CLIENT_SECRET`); any other source adds a matching `SecretStr | None` field (`<id>_api_key`) to `Settings`, a row to the README Configuration table and a line to `.env.example` (`tests/unit/test_docs.py` checks both). A third-party provider may name any variable; `Settings.api_key` then reads the process environment.
- Without the key the registry disables the source with `missing API key: set <VAR>`. Read the key in `__init__` with `settings.api_key(self.info.requires_key)` and keep it private; if it is `None`, `search` and `details` raise `ProviderError(ErrorCode.MISSING_API_KEY, source=..., env_var=...)`.
- **Header keys** (`Authorization`, `x-api-key`): pass `headers={...}` to `get_json`/`post_json`. Headers are never logged and never part of the cache key. **Query keys**: use a parameter on `redact.SECRET_PARAMS` (`key`, `api_key`, `apikey`, `token`, `access_token`, `wskey`, `x-api-key`, `client_id`, `client_secret`); add the name there first if your source uses another one.
- **OAuth client credentials** (Openverse): request the token with `HttpClient.post_form(provider_id, politeness, url, *, form=..., deadline=..., accept=...)`, which is never cached or logged; keep the bearer token in memory and send it as a header. `requires_key` names the secret; a missing client id raises `MISSING_API_KEY` naming the id variable.
- Map the source's bad-key answer (usually HTTP 401/403; catch `HttpStatusError`) to `ProviderError(ErrorCode.API_KEY_REJECTED, source=..., env_var=...)`. Never put the key in a message, cursor, clip id, fixture or sidecar; fixtures show `REDACTED`.
- Follow the source's caching rule with `cache_ttl_s` on every request: `0` when its terms forbid storing responses, a longer value when it asks for one.
- Search APIs that take a JSON body use `HttpClient.post_json(provider_id, politeness, url, *, json_body=..., deadline=..., accept=..., cache_ttl_s=...)`. Retries do not know source-specific caps: never request past a documented limit that answers 5xx.

## Steps for a built-in source

1. **Record fixtures.** Make a few real requests and save trimmed responses under `tests/fixtures/<id>/`: a normal search page, an empty search, a response with one unusable record, a details response, and any error bodies the API serves with HTTP 200. Record the request, date and trimming in `tests/fixtures/<id>/README.md`. Keep only the fields you use.
2. **Write the tests first.** Add `tests/providers/test_<id>.py` with a class that subclasses `ProviderContract` (see below), plus provider-specific tests and license goldens in `tests/fixtures/licenses/<id>/`.
3. **Write the provider** in `src/openfootage/providers/<id>.py`, starting from the template below.
4. **Export it**: end the module with `PROVIDER: Final[ProviderFactory] = ExampleProvider`. Built-in providers are discovered from that export (`openfootage.providers.discover_builtin_providers`); a module without it fails `tests/unit/test_registry.py`. Assert in your test module that your id is in `BUILTIN_PROVIDERS`.
5. **Add a live test** in `tests/live/test_live_<id>.py`, marked `@pytest.mark.live`: one search returns at least one hit with a license, one details call returns at least one rendition.
6. **Document it**: write `docs/sources/<id>.md` (terms, rate limits with links, search mapping, license mapping, renditions, open questions) and add a row to [docs/sources/README.md](sources/README.md). A test checks that every built-in provider has a page and is linked from the index.
7. Run the [checks](../CONTRIBUTING.md#checks) and open a PR.

## Rules

- **Never drop native results.** If a record cannot be offered (not of the lane's media type, missing fields), return it as a `Clip` with `unusable_reason` set; the service hides it as `filtered`. A record you cannot map at all (no or unsafe id, wrong shape) becomes `base.unusable_clip(info, position, reason)`, so a page always holds exactly one clip per native record (`len(clips) == native_count`, checked by the contract suite). The service still tolerates a provider that drops records, but it then consumes the whole window and warns (`upstream_error`) about the records it lost and the visible results it had to skip.
- **Never return an empty page for an error.** Detect error bodies served with HTTP 200 and raise; pass an `accept` check to `HttpClient.get_json` so they are never cached.
- **A page that is not exhausted must cover at least one native result** (`native_count > 0`).
- **Map rights with `licenses.py`** (`build_license`, `unknown_license`, `from_cc_url`, `from_commons_code`). Do not set flags by hand. When in doubt, the license is unknown.
- **No N+1 in search.** `search` makes at most two native requests per window and never one per item.
- **Wire models are private** (`_MyItem`) with `extra="ignore"`. No `Any`; use `object` or `pydantic.JsonValue` at the parsing boundary and validate immediately.
- **Media URLs are untrusted.** Parse them with `parse_url`, `split_url` or `url_allowed` from `openfootage.http`, which treat a malformed URL as absent; `httpx.URL()` and `urlsplit()` raise, and one bad link must cost one item, not the search. The contract suite checks this.
- **Downloads**: `resolve_download` returns HTTPS URLs on `download_host_suffixes` and a concrete rendition id, even for `best`/`smallest`. Use `pick_rendition` unless the source has its own notion of best. If the media host needs a request header, set `DownloadTarget(headers={...})`: it goes only to the host of the target URL, is dropped on a redirect to any other host, and never appears in logs, reprs or the sidecar.
- **Clip ids**: `clip_id_pattern` must accept every real id and reject path traversal; `validate_clip_id` adds the checks every provider shares. URL-encode the id as a path segment. Ids are Windows-safe (no `:`, `/`, `\`).
- **Media types**: list them in `ProviderInfo.media_types`. `search` serves exactly one lane per request (`request.media_type`), and every usable clip of the page has that `media_type`. Clip ids are unique across a provider's media types because `details(clip_id)` must infer the type from the id: where native ids collide, prefix image ids (`photo-123`, `image-123`) and keep video ids unchanged. Images set `duration_s=None` and `width`/`height` when known. Image renditions use the real container (`jpg`, `png`, `webp`, `gif`, `avif`, `tif`, `svg`); IIIF sources build sized URLs (`/full/<w>,/0/default.jpg`, ids `w843`, `w1686`, `max`). Call `pick_rendition(..., media_type=clip.media_type)` so `best`/`smallest` pick web-renderable images. Use `request.commercial_only` to filter licences upstream when the API can (list `ServerFilter.LICENSE`); `request.filters` carries `min_width`/`orientation` hints too.
- **AI-generated items**: add `Caveat.AI_GENERATED` whenever the source flags an item; the service hides such items by default.
- The core never branches on your provider's id. If you need new behaviour in the core, describe it in `ProviderInfo` and open an issue first.

## `ProviderInfo` fields

| Field | Meaning |
|---|---|
| `id` | Lowercase id, `^[a-z][a-z0-9_]{1,31}$`. Used in tool arguments and file names. |
| `name`, `homepage`, `terms_url`, `license_summary` | Shown by `list_sources`. URLs must be `https://`. |
| `protocol_version` | Always `PROTOCOL_VERSION` (currently 2). Protocol-1 third-party providers still load, as video-only. |
| `media_types` | `frozenset` of `MediaType` the provider can search (default `{VIDEO}`). One lane per type. If one type's API has tighter paging caps, set `max_page_size`/`max_offset` to the tighter value. |
| `requires_key` | Name of the environment variable holding an API key, or `None`. Without the key, the source is disabled with a reason. Read it with `settings.api_key(requires_key)`. |
| `default_enabled` | `False` for sources whose search results are mostly "unknown". |
| `paging` | `offset`, `page` or `token`. Use `fetch_page_window` for page-based APIs. |
| `max_page_size` | Largest page the API serves (1–500). |
| `max_offset` | Deep-paging cap, or `None`. Past it the service reports `DEEP_PAGING_LIMIT`. |
| `server_side_filters` | Filters the API applies upstream (`duration`, `min_height`, `min_width`, `orientation`, `license`). The service applies them again anyway. |
| `max_concurrency`, `min_interval_s`, `timeout_s` | Politeness. Follow the source's published limits. `timeout_s=None` uses `OPENFOOTAGE_PROVIDER_TIMEOUT_S`. |
| `download_host_suffixes` | Hosts that media and redirects may use. A suffix matches the host itself and its subdomains. Never list a multi-tenant host (object storage, a user-content CDN). |
| `download_redirect_prefixes` | Optional. Places on shared storage that a download may be redirected to, as `https://<exact host>/<path>/`. |
| `clip_id_pattern` | Regular expression every clip id must fully match. |

## Template

```python
"""Example Archive provider."""

from typing import ClassVar, Final
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, ProviderError
from openfootage.http import HttpClient, HttpStatusError
from openfootage.licenses import AttributionParts
from openfootage.models import Clip, ClipDetails, Confidence, License, MediaType, Rendition, RightsBasis
from openfootage.providers.base import (
    PROTOCOL_VERSION,
    DownloadTarget,
    Paging,
    ProviderFactory,
    ProviderInfo,
    ProviderPage,
    ProviderSearch,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://api.example.org"


class _Item(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str
    license_url: str | None = None
    author: str | None = None
    duration: float | None = None
    height: int | None = None


class _File(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    url: str
    height: int | None = None
    bytes: int | None = None


class _Details(_Item):
    files: list[_File] = []


def _no_error(body: JsonValue) -> bool:
    # Errors served with HTTP 200 must be rejected so they are retried and never cached.
    return not (isinstance(body, dict) and "error" in body)


class ExampleProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="example",
        name="Example Archive",
        homepage="https://example.org",
        terms_url="https://example.org/terms",
        license_summary="Per-item Creative Commons licenses",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.OFFSET,
        max_page_size=50,
        max_offset=10_000,
        max_concurrency=2,
        min_interval_s=0.2,
        download_host_suffixes=("media.example.org",),
        clip_id_pattern=r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    def _page_url(self, clip_id: str) -> str:
        return f"https://example.org/clips/{quote(clip_id, safe='')}"

    def _license(self, item: _Item) -> License:
        parts = AttributionParts(title=item.title, author=item.author, source_name=self.info.name, page_url=self._page_url(item.id))
        mapped = licenses.from_cc_url(item.license_url) if item.license_url else None
        if mapped is None:
            return licenses.unknown_license(parts)
        license_id, version = mapped
        # from_cc_url also recognises CC0 and the public-domain tools; choose the basis that matches the id.
        basis = RightsBasis.CC0 if license_id == "CC0-1.0" else RightsBasis.CC_LICENSE
        return licenses.build_license(
            license_id=license_id, basis=basis, confidence=Confidence.EXPLICIT_PER_ITEM, parts=parts, version=version
        )

    def _clip(self, item: _Item) -> Clip:
        return Clip(
            source=self.info.id,
            clip_id=item.id,
            title=item.title,
            duration_s=item.duration,
            height=item.height,
            page_url=self._page_url(item.id),
            creator=item.author,
            license=self._license(item),
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        params: dict[str, str | int] = {"q": request.query, "offset": request.offset, "limit": request.size}
        body = await self._http.get_json(
            self.info.id, self._politeness, f"{API}/search", params=params, deadline=request.deadline, accept=_no_error
        )
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        raw_items = body["results"]
        assert isinstance(raw_items, list)
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            try:
                clips.append(self._clip(_Item.model_validate(raw)))
            except ValidationError:
                clips.append(unusable_clip(self.info, position, "unparseable record"))  # never dropped
        return ProviderPage(
            clips=tuple(clips),
            native_count=len(raw_items),
            exhausted=len(raw_items) < request.size,
        )

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        try:
            body = await self._http.get_json(self.info.id, self._politeness, f"{API}/items/{quote(clip_id, safe='')}", accept=_no_error)
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        try:
            item = _Details.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected details shape") from None
        renditions = tuple(
            Rendition(id=f.name, url=f.url, container=f.name.rsplit(".", 1)[-1], height=f.height, bytes=f.bytes) for f in item.files
        )
        return ClipDetails(clip=self._clip(item), renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=details.clip.media_type)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = ExampleProvider
```

`tests/providers/fake_provider.py` is a complete worked example that passes the contract suite, including deep-paging handling, unusable records and an image lane (`FakeProvider` serves video and image; `ImageOnlyFakeProvider` serves images only).

## The contract suite

`tests/providers/contract.py` defines `ProviderContract`. Subclass it in a `Test*` class and implement the hooks; the suite then checks `ProviderInfo`, clip mapping, license consistency, HTTP-200 error bodies (raised and never cached), 5xx and malformed JSON, empty results, progress on non-exhausted pages, `native_count` with dropped records, native paging parameters for a mid-page offset, the deep-paging cap, clip-id validation against traversal samples, HTTPS and allowlisted download URLs, concrete rendition ids, unique rendition ids, the User-Agent, and that no request escapes the respx mocks.

| Hook | Return |
|---|---|
| `make_provider(http, settings)` | Your provider instance. |
| `search_fixture()` | A recorded, non-empty search response body. |
| `empty_fixture()` | A search response with no results. |
| `unusable_item_fixture()` | A search response with one unusable record, and the number of native records in it. |
| `details_fixture(respx_mock)` | Installs the routes a `details` call needs; returns the clip id to ask for. |
| `route_search(respx_mock, response)` | Routes every search request to `response`; returns the route. |
| `expected_native_params(offset, size)` | The query parameters (a subset per request) your provider must send for that window. |
| `error_200_fixture()` | Optional: an error body served with HTTP 200, or `None`. |
| `deep_paging_response()` | Optional: the response past the deep-paging cap, or `None`. |
| `settings()` | Optional: the `Settings` the provider is built with (default `Settings()`). Keyed providers return one with a fake test key, e.g. `Settings(pexels_api_key="test-key-not-real")`. |
| `native_params(request)` | Optional: the native paging parameters of one search request (default: its URL query). JSON-body APIs parse `request.content`. |
| `search_method` | Optional class attribute: the HTTP method of search requests (default `"GET"`). |
| `rejected_key_response()` | Optional: how a keyed source answers a bad key (default HTTP 401); the provider must raise `api_key_rejected`. |
| `assert_key_sent(request, key)` | Optional: checks one request carries the key (default: URL or a header value). OAuth sources override it (the secret is in the token request's form body, the other requests carry the token). |
| `extra_secrets()` | Optional: further secret values (a client id, a test token) checked like the key: never in redacted URLs, cache keys, logs, `repr(provider)` or `ProviderInfo`. |
| `media_types(info)` | Optional: the lanes to check (default: every media type the provider supports). |
| `image_search_fixture()` | Required when the provider supports **video and image**: a recorded, non-empty image search response. |
| `route_image_search(respx_mock, response)` | Optional: routes image searches (default: `route_search`). |
| `image_details_fixture(respx_mock)` | Required when the provider supports **video and image**: installs an image's details routes and returns its clip id. |

The base hooks (`search_fixture`, `details_fixture`, …) describe the provider's **primary lane**: video when it supports video, image otherwise. An image-only provider therefore implements only the base hooks. For every provider with an image lane the suite also checks that image hits have `media_type="image"` and `duration_s=None`, that details of an image id return an image clip, that image renditions use an image container on an allowlisted HTTPS host, that `best`/`smallest` resolve to a web-renderable container when one exists, at most two requests per image window, and that clip ids are unique across the video and image fixtures.

For a provider with `requires_key`, the suite also checks that the test key is sent (header or query), never appears in a redacted URL, a cache key, a log record, an error, `repr(provider)` or `ProviderInfo`, that a refused key gives `api_key_rejected`, and that a provider built without the key raises `missing_api_key` from `search` and `details` without any request.

```python
import httpx
import respx
from pydantic import JsonValue

from openfootage.config import Settings
from openfootage.http import HttpClient
from openfootage.providers.base import Provider
from openfootage.providers.example import API, ExampleProvider
from tests.providers.contract import ProviderContract


class TestExampleContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return ExampleProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        return load_fixture("example/search_page1.json")

    def empty_fixture(self) -> JsonValue:
        return {"results": []}

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        return load_fixture("example/search_unusable.json"), 3

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        respx_mock.get(f"{API}/items/abc").respond(200, json=load_fixture("example/item_abc.json"))
        return "abc"

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(f"{API}/search").mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        return [{"q": "apollo", "offset": str(offset), "limit": str(size)}]
```

(`load_fixture` stands for a small helper that reads JSON from `tests/fixtures/`.)

## Shipping a provider as a separate package

Third-party providers register through the `openfootage.providers` entry-point group. The entry point names a provider class (or any factory taking `(http, settings)`):

```toml
# pyproject.toml of your package
[project]
dependencies = ["openfootage>=0.1,<0.2"]

[project.entry-points."openfootage.providers"]
example = "openfootage_example:ExampleProvider"
```

When the package is installed in the same environment as openfootage, the source appears in `list_sources` with `origin: external`, and every hit from it carries `origin: "external"` so users can weigh its license claims. With `uvx`, add it with `uvx --with openfootage-example openfootage serve`.

- A provider that fails to import, has no valid `ProviderInfo`, uses a `protocol_version` other than 1 or 2, or reuses an existing id is skipped and reported as a `provider_load_failed` warning. It never stops the server. Built-in providers win id clashes.
- Users can turn all external providers off with `OPENFOOTAGE_DISABLE_EXTERNAL_PROVIDERS=1`.

**Running the contract suite in your package.** In v0.1 the suite lives in the openfootage repository's `tests/` folder and is not part of the wheel. Copy `tests/providers/contract.py` from the release tag you depend on into your own tests (it is Apache-2.0 licensed), install `pytest`, `anyio`, `respx` and `openfootage`, set `anyio_mode = "auto"` in your pytest configuration (the suite's tests are `async def`), and subclass `ProviderContract` as above. Re-copy it when you move to a new openfootage minor version; the protocol version tells you when the interface changed.
