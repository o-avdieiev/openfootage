"""Openverse images (``api.openverse.org``), with a registered OAuth client.

Openverse indexes openly licensed images from many sources (Flickr, museums, libraries). It reports a licence per item
but does not verify it, so licences from community uploads (Flickr and the like) carry ``uploader-asserted``
confidence and only an allowlist of institutional sources gets ``collection-default``. A licence code or URL that
cannot be mapped, or that contradicts the other, is unknown. Anonymous access allows only 10 searches a day, so the
provider needs a registered client (``client_credentials`` token, cached in memory until shortly before it expires).
"""

import asyncio
import time
from collections.abc import Callable
from typing import ClassVar, Final
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, host_allowed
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
    ServerFilter,
    fetch_page_window,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://api.openverse.org/v1"
IMAGES_URL: Final = f"{API}/images/"
TOKEN_URL: Final = f"{API}/auth_tokens/token/"
SITE: Final = "https://openverse.org"
SOURCE_NAME: Final = "Openverse"
CLIENT_ID_ENV: Final = "OPENFOOTAGE_OPENVERSE_CLIENT_ID"
CLIENT_SECRET_ENV: Final = "OPENFOOTAGE_OPENVERSE_CLIENT_SECRET"
# Commons is searched directly with reviewed licences; Sketchfab and Thingiverse hold 3D models, not images.
EXCLUDED_SOURCES: Final = "wikimedia,sketchfab,thingiverse"
# "Pagination depth may not exceed 240" for anonymous requests; the registered limit is not yet verified.
DEPTH_CAP: Final = 240
TOKEN_MARGIN_S: Final = 60.0
DEFAULT_TOKEN_LIFETIME_S: Final = 3600.0
# Exact image hosts seen in recorded responses. Items on any other host are unusable until their host is recorded.
DOWNLOAD_HOSTS: Final = ("live.staticflickr.com", "d1lfxha3ugu3d4.cloudfront.net")
# Institutional sources whose licence statements are the institution's own (collection-level policies).
INSTITUTIONAL_SOURCES: Final = frozenset(
    {
        "met",
        "nasa",
        "clevelandmuseum",
        "brooklynmuseum",
        "rijksmuseum",
        "sciencemuseum",
        "smk",
        "museumsvictoria",
        "nypl",
        "wellcome_collection",
        "national_museum_of_finland",
        "digitaltmuseum",
        "bib_gulbenkian",
        "europeana",
        "katmai_nps",
    }
)
INSTITUTIONAL_PREFIXES: Final = ("smithsonian_", "finnish_")
_CC_CODES: Final = frozenset({"by", "by-sa", "by-nc", "by-nc-sa", "by-nd", "by-nc-nd"})
_CC_VERSIONS: Final = frozenset({"1.0", "2.0", "2.5", "3.0", "4.0"})
_CONTAINERS: Final = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "gif": "gif", "webp": "webp", "tif": "tif", "tiff": "tif", "svg": "svg"}
UUID_PATTERN: Final = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


class _Image(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str | None = None
    creator: str | None = None
    url: str | None = None
    thumbnail: str | None = None
    width: int | None = None
    height: int | None = None
    filetype: str | None = None
    filesize: int | None = None
    license: str | None = None
    license_version: str | None = None
    license_url: str | None = None
    source: str | None = None
    provider: str | None = None
    foreign_landing_url: str | None = None
    mature: bool | None = None
    attribution: str | None = None


def _has_results(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("results"), list)


def _is_image(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("id"), str)


def _is_token(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("access_token"), str) and bool(body["access_token"])


def _positive_int(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _clean(text: str | None) -> str | None:
    return " ".join((text or "").split()) or None


def map_license(code: str | None, version: str | None, url: str | None) -> tuple[str, RightsBasis, str | None] | None:
    """``(id, basis, version)`` for an Openverse licence code/version, or ``None`` when it cannot be trusted.

    ``sampling+``, ``nc-sampling+`` and unknown codes are unmapped. A ``license_url`` that is not a recognised CC URL,
    or that names another licence than the code, is contradicting evidence: the licence is then unknown.
    """
    text = (code or "").strip().lower()
    ver = (version or "").strip() or None
    mapped: tuple[str, RightsBasis, str | None] | None
    if text == "cc0":
        mapped = ("CC0-1.0", RightsBasis.CC0, "1.0")
    elif text == "pdm":
        mapped = (licenses.PD_MARK, RightsBasis.PD_MARK, "1.0")
    elif text in _CC_CODES and ver in _CC_VERSIONS:
        mapped = (f"CC-{text.upper()}-{ver}", RightsBasis.CC_LICENSE, ver)
    else:
        mapped = None
    if mapped is None or not url:
        return mapped
    from_url = licenses.from_cc_url(url)
    if from_url is None or from_url[0] != mapped[0]:
        return None
    return mapped


def is_institutional(source: str | None) -> bool:
    name = (source or "").strip().lower()
    return name in INSTITUTIONAL_SOURCES or name.startswith(INSTITUTIONAL_PREFIXES)


def _container(image: _Image) -> str | None:
    container = _CONTAINERS.get((image.filetype or "").strip().lower())
    if container is not None:
        return container
    suffix = urlsplit(image.url or "").path.rsplit("/", 1)[-1].rpartition(".")
    return _CONTAINERS.get(suffix[2].lower()) if suffix[1] else None


class OpenverseProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="openverse",
        name="Openverse",
        homepage=SITE,
        terms_url="https://docs.openverse.org/terms_of_service.html",
        license_summary="Per-item Creative Commons licences and public-domain marks as reported (not verified) by Openverse",
        protocol_version=PROTOCOL_VERSION,
        requires_key=CLIENT_SECRET_ENV,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=20,
        max_offset=DEPTH_CAP,
        server_side_filters=frozenset({ServerFilter.LICENSE}),
        max_concurrency=1,
        min_interval_s=1.0,
        timeout_s=None,
        download_host_suffixes=DOWNLOAD_HOSTS,
        clip_id_pattern=UUID_PATTERN,
        media_types=frozenset({MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self._client_id = settings.api_key(CLIENT_ID_ENV)
        self._client_secret = settings.api_key(CLIENT_SECRET_ENV)
        self._token: str | None = None
        self._token_expiry = 0.0
        self._token_lock = asyncio.Lock()
        self._clock: Callable[[], float] = time.monotonic

    def __repr__(self) -> str:
        state = "set" if self._client_id and self._client_secret else "unset"
        return f"{type(self).__name__}(client={state})"

    # --- auth ----------------------------------------------------------------------------------------------------

    def _credentials(self) -> tuple[str, str]:
        if self._client_secret is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=CLIENT_SECRET_ENV)
        if self._client_id is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=CLIENT_ID_ENV)
        return self._client_id, self._client_secret

    def _rejected(self) -> ProviderError:
        return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=CLIENT_SECRET_ENV)

    async def _access_token(self, deadline: float | None) -> str:
        async with self._token_lock:
            now = self._clock()
            if self._token is not None and now < self._token_expiry:
                return self._token
            client_id, client_secret = self._credentials()
            form = {"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret}
            try:
                body = await self._http.post_form(self.info.id, self._politeness, TOKEN_URL, form=form, deadline=deadline, accept=_is_token)
            except HttpStatusError as exc:
                if exc.status in (400, 401, 403):
                    raise self._rejected() from None
                raise
            if not isinstance(body, dict) or not isinstance(token := body.get("access_token"), str):  # pragma: no cover - _is_token
                raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected token response")
            lifetime = body.get("expires_in")
            seconds = float(lifetime) if isinstance(lifetime, int | float) and lifetime > 0 else DEFAULT_TOKEN_LIFETIME_S
            self._token = token
            self._token_expiry = now + max(0.0, seconds - TOKEN_MARGIN_S)
            return token

    async def _get(
        self, url: str, *, params: dict[str, str | int] | None, deadline: float | None, accept: Callable[[JsonValue], bool]
    ) -> JsonValue:
        """GET with the bearer token; on HTTP 401 the token is renewed once (it may have been revoked or expired)."""
        self._credentials()
        for attempt in range(2):
            token = await self._access_token(deadline)
            try:
                return await self._http.get_json(
                    self.info.id,
                    self._politeness,
                    url,
                    params=params,
                    deadline=deadline,
                    accept=accept,
                    error_body=True,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except HttpStatusError as exc:
                if exc.status == 401 and attempt == 0:
                    self._token = None
                    continue
                if exc.status in (401, 403):
                    raise self._rejected() from None
                raise
        raise AssertionError("unreachable")  # pragma: no cover

    # --- mapping -------------------------------------------------------------------------------------------------

    def _license(self, image: _Image, title: str, creator: str | None, page_url: str) -> License:
        parts = AttributionParts(title=title, author=creator, source_name=SOURCE_NAME, page_url=page_url)
        statement = _clean(image.attribution)
        mapped = map_license(image.license, image.license_version, image.license_url)
        if mapped is None:
            raw = " ".join(p for p in (image.license, image.license_version) if p) or "none"
            note = f"Openverse licence '{raw}' could not be mapped to a reusable licence."
            return licenses.unknown_license(parts, source_statement=f"{note} {statement}" if statement else note)
        license_id, basis, version = mapped
        confidence = Confidence.COLLECTION_DEFAULT if is_institutional(image.source) else Confidence.UPLOADER_ASSERTED
        return licenses.build_license(
            license_id=license_id, basis=basis, confidence=confidence, parts=parts, version=version, source_statement=statement
        )

    def _clip(self, image: _Image) -> Clip | None:
        try:
            clip_id = validate_clip_id(self.info, image.id)
        except OpenFootageError:
            return None
        landing = image.foreign_landing_url
        page_url = landing if landing is not None and landing.startswith("https://") else f"{SITE}/image/{clip_id}"
        title = _clean(licenses.strip_html(image.title)) if image.title else None
        title = title or f"Openverse image {clip_id}"
        creator = _clean(image.creator)
        thumbnail = image.thumbnail if image.thumbnail is not None and image.thumbnail.startswith("https://") else None
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            title=title,
            width=_positive_int(image.width),
            height=_positive_int(image.height),
            thumbnail_url=thumbnail,
            page_url=page_url,
            creator=creator,
            license=self._license(image, title, creator, page_url),
        )

    def _download_url(self, image: _Image) -> str | None:
        url = image.url
        if url is None or not url.startswith("https://"):
            return None
        return url if host_allowed(httpx.URL(url), self.info.download_host_suffixes) else None

    def _search_clip(self, raw: JsonValue, position: int) -> Clip:
        try:
            image = _Image.model_validate(raw)
        except ValidationError:
            return unusable_clip(self.info, position, "unusable record")
        clip = self._clip(image)
        if clip is None:
            return unusable_clip(self.info, position, "unusable record")
        if image.mature:
            return unusable_clip(self.info, position, "mature content")
        if self._download_url(image) is None:
            return unusable_clip(self.info, position, "image host not allowlisted")
        return clip

    # --- search --------------------------------------------------------------------------------------------------

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int) -> ProviderPage:
        if page * page_size > DEPTH_CAP:
            return self._deep_paging_page()
        params: dict[str, str | int] = {
            "q": request.query,
            "page": page,
            "page_size": page_size,
            "mature": "false",
            "excluded_source": EXCLUDED_SOURCES,
        }
        if request.commercial_only:
            params["license_type"] = "commercial"
        try:
            body = await self._get(IMAGES_URL, params=params, deadline=request.deadline, accept=_has_results)
        except HttpStatusError as exc:
            if exc.status == 400 and "depth" in str(exc.body).lower():
                return self._deep_paging_page()
            raise
        if not isinstance(body, dict) or not isinstance(raw_results := body.get("results"), list):  # pragma: no cover - accept
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clips = tuple(self._search_clip(raw, position) for position, raw in enumerate(raw_results))
        total, page_count = body.get("result_count"), body.get("page_count")
        last_page = isinstance(page_count, int) and page >= page_count
        return ProviderPage(
            clips=clips,
            native_count=len(raw_results),
            exhausted=last_page or len(raw_results) < page_size,
            total=total if isinstance(total, int) else None,
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        self._credentials()
        if request.offset >= DEPTH_CAP:
            return self._deep_paging_page()

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size)

        return await fetch_page_window(request.offset, min(request.size, self.info.max_page_size), fetch)

    # --- details -------------------------------------------------------------------------------------------------

    async def _record(self, clip_id: str) -> _Image:
        try:
            body = await self._get(f"{IMAGES_URL}{clip_id}/", params=None, deadline=None, accept=_is_image)
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        try:
            image = _Image.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape") from None
        if image.id != clip_id or image.mature:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return image

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        image = await self._record(clip_id)
        clip = self._clip(image)
        if clip is None:  # pragma: no cover - the id was validated above
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        renditions: tuple[Rendition, ...] = ()
        url, container = self._download_url(image), _container(image)
        if url is not None and container is not None:
            rendition = Rendition(
                id="image",
                url=url,
                container=container,
                width=clip.width,
                height=clip.height,
                bytes=_positive_int(image.filesize),
            )
            renditions = (rendition,)
        return ClipDetails(clip=clip, renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=MediaType.IMAGE)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = OpenverseProvider
