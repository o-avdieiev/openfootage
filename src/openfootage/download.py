"""Safe downloads: generated filenames inside the download root, content checks, atomic writes and ``.license.json`` sidecars.

The caller never supplies a URL or a path. The URL comes from the provider (and every redirect hop is checked
against its host allowlist by ``HttpClient.stream_download``); the filename is generated here.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Final

import httpx
import platformdirs
from pydantic import JsonValue

from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, Politeness
from openfootage.models import SIDECAR_SCHEMA, SIDECAR_SCHEMAS_READ, Clip, DownloadResult, License, MediaType
from openfootage.providers.base import DownloadTarget, Provider, ProviderInfo
from openfootage.redact import redact_url

logger = logging.getLogger(__name__)

VIDEO_CONTENT_TYPES: Final = ("video/", "application/ogg", "application/mp4", "application/octet-stream")
IMAGE_CONTENT_TYPES: Final = ("image/", "application/octet-stream")
CONTENT_TYPES: Final = {MediaType.VIDEO: VIDEO_CONTENT_TYPES, MediaType.IMAGE: IMAGE_CONTENT_TYPES}
QUICKTIME_ATOMS: Final = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")
AVIF_BRANDS: Final = (b"avif", b"avis")
SVG_MIME: Final = "image/svg+xml"
MAX_PATH_CHARS: Final = 200
SAFE_EXTENSIONS: Final = frozenset(
    {"mp4", "m4v", "mov", "webm", "mkv", "ogv", "ogg", "mpg", "mpeg", "ts", "avi"}
    | {"jpg", "jpeg", "png", "gif", "webp", "tif", "tiff", "avif", "svg"}
)
FALLBACK_EXTENSION: Final = "bin"
SIDECAR_SUFFIX: Final = ".license.json"
SLUG_MAX_CHARS: Final = 60
SNIFF_BYTES: Final = 2048  # enough for an SVG root element after an XML prolog, editor comments and a DOCTYPE
# Atomic groups: the bytes are untrusted, and a comment that may span others would backtrack exponentially.
_SVG_ROOT_RE: Final = re.compile(
    rb"(?:\xef\xbb\xbf)?(?>\s++|<\?.*?\?>|<!--.*?-->|<!DOCTYPE\s+svg\b[^>\[]*+(?:\[.*?\]\s*+)?>)*+<svg(?=[\s/>])",
    re.DOTALL | re.IGNORECASE,
)
CHUNK_BYTES: Final = 1024 * 1024
DOWNLOAD_TIMEOUT_S: Final = 30.0
WINDOWS_RESERVED: Final = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))})
_CHECKSUM_ALGORITHMS: Final = frozenset({"md5", "sha1", "sha256"})
_SOURCE_RE: Final = re.compile(r"[a-z][a-z0-9_]{1,31}")
_NOT_SLUG_RE: Final = re.compile(r"[^a-z0-9]+")
_TEMP_PREFIX: Final = ".openfootage-"


def _invalid(detail: str) -> OpenFootageError:
    return OpenFootageError(ErrorCode.INVALID_ARGUMENT, detail=detail)


def default_download_dir() -> Path:
    """``<user downloads>/openfootage``; never the current working directory."""
    return Path(platformdirs.user_downloads_dir()) / "openfootage"


def _slug(title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    slug = _NOT_SLUG_RE.sub("-", ascii_title).strip("-")[:SLUG_MAX_CHARS].rstrip("-")
    if not slug or slug.upper() in WINDOWS_RESERVED:
        return "clip"
    return slug


def safe_filename(source: str, clip_id: str, rendition_id: str, title: str, ext: str) -> str:
    """``<source>-<sha1(clip_id + "\\0" + rendition_id)[:12]>-<slug≤60>.<ext>``: ASCII only, no separators or reserved names."""
    if _SOURCE_RE.fullmatch(source) is None:
        raise _invalid("source id is not valid")
    digest = hashlib.sha1(f"{clip_id}\0{rendition_id}".encode(), usedforsecurity=False).hexdigest()[:12]
    extension = ext.lower() if ext.lower() in SAFE_EXTENSIONS else FALLBACK_EXTENSION
    return f"{source}-{digest}-{_slug(title)}.{extension}"


def _fit(filename: str, budget: int) -> str:
    """Shorten the slug part of a generated name until it fits ``budget`` characters."""
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = ext, ""
    suffix = f".{ext}" if ext else ""
    parts = stem.split("-", 2)
    prefix = "-".join(parts[:2])
    slug = parts[2] if len(parts) == 3 else ""
    room = budget - len(prefix) - len(suffix) - 1
    slug = slug[: max(room, 0)].rstrip("-")
    fitted = f"{prefix}-{slug}{suffix}" if slug else f"{prefix}{suffix}"
    if len(fitted) > budget:
        raise _invalid(f"the download directory path is too long (paths are limited to {MAX_PATH_CHARS} characters)")
    return fitted


def target_path(root: Path, filename: str) -> Path:
    """Resolve ``root/filename``, keep it (and its sidecar) within the path budget, and refuse anything outside ``root``."""
    if not filename or filename.startswith(".") or any(ch in filename for ch in "/\\\0"):
        raise _invalid("unsafe file name")
    base = root.expanduser().resolve()
    budget = MAX_PATH_CHARS - len(str(base)) - 1 - len(SIDECAR_SUFFIX)
    if len(filename) > budget:
        filename = _fit(filename, budget)
    candidate = base / filename
    resolved = candidate.resolve()
    # ``resolved != candidate`` only when the target is a symlink; never write through one.
    if resolved != candidate or not resolved.is_relative_to(base):
        raise _invalid("the target path escapes the download directory")
    return resolved


def sniff_video(head: bytes) -> str | None:
    """Identify a video container from its first bytes, or return None (HTML error pages, images, audio...)."""
    if len(head) >= 8 and head[4:8] in QUICKTIME_ATOMS:
        return "mp4/mov"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    if head.startswith(b"OggS"):
        return "ogg"
    if head.startswith(b"\x00\x00\x01\xba"):
        return "mpeg-ps"
    if head.startswith(b"\x47"):
        return "mpeg-ts"
    if head.startswith(b"RIFF") and head[8:12] == b"AVI ":
        return "avi"
    return None


def sniff_image(head: bytes, mime: str = "") -> str | None:
    """Identify an image format from its first bytes, or return None.

    AVIF needs an ``ftyp`` box with an AVIF brand (so an MP4 never passes as an image). SVG is text: it is accepted only
    when the server declared ``image/svg+xml`` and the root element is ``<svg`` within the sniffed bytes, after at most a
    prolog, comments and an SVG DOCTYPE (so no XHTML page passes). openfootage never parses or renders the SVG.
    """
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head[4:8] == b"ftyp" and head[8:12] in AVIF_BRANDS:
        return "avif"
    if mime == SVG_MIME and _SVG_ROOT_RE.match(head[:SNIFF_BYTES]):
        return "svg"
    return None


def sniff(media_type: MediaType, head: bytes, mime: str) -> str | None:
    """The format of a download for a clip of ``media_type``; bytes of the other media type never pass.

    Image signatures are checked first for video too: the MPEG-TS sync byte is ``G`` (GIF) and AVIF uses ``ftyp``.
    """
    image = sniff_image(head, mime)
    if media_type is MediaType.IMAGE:
        return image
    return None if image is not None else sniff_video(head)


def sidecar_for(path: Path) -> Path:
    return path.with_name(path.name + SIDECAR_SUFFIX)


def build_sidecar(clip: Clip, target: DownloadTarget, sha256: str, retrieved_at: datetime) -> dict[str, JsonValue]:
    """Durable licence evidence for one downloaded file. URLs are recorded with secrets redacted."""
    rendition: dict[str, JsonValue] = target.rendition.model_dump(mode="json")
    rendition["url"] = redact_url(target.rendition.url)
    return {
        "schema_version": SIDECAR_SCHEMA,
        "source": clip.source,
        "clip_id": clip.clip_id,
        "media_type": clip.media_type.value,
        "title": clip.title,
        "page_url": redact_url(clip.page_url),
        "media_url": redact_url(target.url),
        "rendition": rendition,
        "license": clip.license.model_dump(mode="json"),
        "attribution_text": clip.license.attribution_text,
        "retrieved_at": _timestamp(retrieved_at),
        "sha256": sha256,
    }


def _hash_file(path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_BYTES):
            hasher.update(chunk)
            size += len(chunk)
    return hasher.hexdigest(), size


def existing_download(path: Path, rendition_id: str) -> DownloadResult | None:
    """Return the earlier download at ``path`` if its sidecar names the same rendition and the file's SHA-256 matches."""
    sidecar_path = sidecar_for(path)
    if not path.is_file() or not sidecar_path.is_file():
        return None
    try:
        data = json.loads(sidecar_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") not in SIDECAR_SCHEMAS_READ:
            return None
        rendition = data.get("rendition")
        if not isinstance(rendition, dict) or rendition.get("id") != rendition_id:
            return None
        license_ = License.model_validate_json(json.dumps(data.get("license")))
        sha256, size = _hash_file(path)
    except (OSError, ValueError):  # unreadable or corrupt evidence: download again
        return None
    if sha256 != data.get("sha256"):
        return None
    return DownloadResult(
        path=str(path),
        sidecar_path=str(sidecar_path),
        bytes=size,
        sha256=sha256,
        rendition=rendition_id,
        already_present=True,
        license=license_,
    )


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def refresh_sidecar_license(sidecar_path: Path, license_: License, checked_at: datetime) -> None:
    """Record the current licence in an existing sidecar; ``retrieved_at`` keeps the time the file was fetched."""
    data = json.loads(sidecar_path.read_text(encoding="utf-8"))
    data["license"] = license_.model_dump(mode="json")
    data["attribution_text"] = license_.attribution_text
    data["license_checked_at"] = _timestamp(checked_at)
    atomic_write_json(sidecar_path, data)


def atomic_write_json(path: Path, data: Mapping[str, JsonValue]) -> None:
    """Write JSON to a temp file in the same directory and rename it into place."""
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=_TEMP_PREFIX, suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _content_type_allowed(value: str | None, media_type: MediaType = MediaType.VIDEO) -> tuple[bool, str]:
    if value is None:
        return True, ""
    mime = value.split(";", 1)[0].strip().lower()
    allowed = any(mime.startswith(t) if t.endswith("/") else mime == t for t in CONTENT_TYPES[media_type])
    return allowed, mime


def _checksum_spec(checksum: str | None) -> tuple[str, str] | None:
    """``"md5:<hex>"`` (also sha1/sha256) → algorithm and expected digest; unknown formats are skipped."""
    if not checksum:
        return None
    algorithm, sep, expected = checksum.partition(":")
    algorithm = algorithm.strip().lower()
    if not sep or algorithm not in _CHECKSUM_ALGORITHMS:
        logger.debug("ignoring checksum in an unknown format")
        return None
    return algorithm, expected.strip().lower()


async def _stream_to(
    fh: IO[bytes],
    http: HttpClient,
    info: ProviderInfo,
    politeness: Politeness,
    target: DownloadTarget,
    max_bytes: int,
    media_type: MediaType = MediaType.VIDEO,
) -> tuple[str, int]:
    source = info.id
    sha256 = hashlib.sha256()
    spec = _checksum_spec(target.rendition.checksum)
    verifier = hashlib.new(spec[0], usedforsecurity=False) if spec is not None else None
    too_large = OpenFootageError(ErrorCode.DOWNLOAD_TOO_LARGE, source=source, max_bytes=max_bytes)
    head = b""
    total = 0
    async with http.stream_download(
        source,
        politeness,
        target.url,
        allowed_suffixes=info.download_host_suffixes,
        redirect_prefixes=info.download_redirect_prefixes,
        headers=target.headers,
    ) as response:
        allowed, mime = _content_type_allowed(response.headers.get("Content-Type"), media_type)
        if not allowed:
            raise OpenFootageError(ErrorCode.DOWNLOAD_BAD_CONTENT, source=source, detail=f"the server sent '{mime}'")
        length = response.headers.get("Content-Length", "")
        if length.isdigit() and int(length) > max_bytes:
            raise too_large
        try:
            async for chunk in response.aiter_bytes(CHUNK_BYTES):
                total += len(chunk)
                if total > max_bytes:
                    raise too_large
                if len(head) < SNIFF_BYTES:
                    head += chunk[: SNIFF_BYTES - len(head)]
                fh.write(chunk)
                sha256.update(chunk)
                if verifier is not None:
                    verifier.update(chunk)
        except httpx.HTTPError as exc:
            raise OpenFootageError(ErrorCode.DOWNLOAD_FAILED, source=source, detail=type(exc).__name__) from None
    if sniff(media_type, head, mime) is None:
        detail = f"the first bytes match no known {media_type.value} format"
        raise OpenFootageError(ErrorCode.DOWNLOAD_BAD_CONTENT, source=source, detail=detail)
    if spec is not None and verifier is not None and verifier.hexdigest() != spec[1]:
        raise OpenFootageError(ErrorCode.DOWNLOAD_FAILED, source=source, detail=f"checksum mismatch ({spec[0]})")
    return sha256.hexdigest(), total


def _write_failed(source: str, exc: OSError) -> OpenFootageError:
    return OpenFootageError(ErrorCode.DOWNLOAD_FAILED, source=source, detail=f"could not write the file ({type(exc).__name__})")


async def download(
    http: HttpClient,
    provider: Provider,
    clip: Clip,
    target: DownloadTarget,
    *,
    root: Path,
    max_bytes: int,
    politeness: Politeness | None = None,
) -> DownloadResult:
    """Download ``target`` under ``root`` with its sidecar, or return the identical earlier download.

    An earlier download is never fetched again, but it is reported with the clip's *current* licence, and its sidecar
    is updated (``license_checked_at``) when that licence differs from the recorded one.
    """
    info = provider.info
    rendition_id = target.rendition.id
    path = target_path(root, safe_filename(info.id, clip.clip_id, rendition_id, clip.title, target.suggested_ext))
    existing = await asyncio.to_thread(existing_download, path, rendition_id)
    if existing is not None:
        logger.info("already downloaded: %s", path)
        if existing.license != clip.license:
            try:
                await asyncio.to_thread(refresh_sidecar_license, Path(existing.sidecar_path), clip.license, datetime.now(UTC))
            except OSError as exc:
                raise _write_failed(info.id, exc) from None
        return existing.model_copy(update={"license": clip.license})
    if politeness is None:
        timeout = info.timeout_s if info.timeout_s is not None else DOWNLOAD_TIMEOUT_S
        politeness = Politeness(max_concurrency=info.max_concurrency, min_interval_s=info.min_interval_s, timeout_s=timeout)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=_TEMP_PREFIX, suffix=".part")
    except OSError as exc:
        raise _write_failed(info.id, exc) from None
    tmp = Path(tmp_name)
    try:
        try:
            with os.fdopen(fd, "wb") as fh:
                sha256, size = await _stream_to(fh, http, info, politeness, target, max_bytes, clip.media_type)
            os.replace(tmp, path)
        except OSError as exc:
            raise _write_failed(info.id, exc) from None
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    sidecar_path = sidecar_for(path)
    try:
        atomic_write_json(sidecar_path, build_sidecar(clip, target, sha256, datetime.now(UTC)))
    except OSError as exc:
        path.unlink(missing_ok=True)  # never leave a file without its licence evidence
        raise _write_failed(info.id, exc) from None
    logger.info("downloaded %s (%d bytes) from %s", path, size, redact_url(target.url))
    return DownloadResult(
        path=str(path),
        sidecar_path=str(sidecar_path),
        bytes=size,
        sha256=sha256,
        rendition=rendition_id,
        already_present=False,
        license=clip.license,
    )
