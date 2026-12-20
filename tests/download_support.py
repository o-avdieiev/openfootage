"""Shared builders for download tests: a clip, a download target and an HTTP client, all without network access."""

import random
from typing import Final

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import Clip, MediaType, Rendition
from openfootage.providers.base import DownloadTarget
from tests.providers.fake_provider import MEDIA_HOST, FakeProvider, scripted_license

MEDIA_URL: Final = f"https://{MEDIA_HOST}/files/apollo-orig.mp4"
MP4_HEAD: Final = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
MP4_BODY: Final = MP4_HEAD + b"\x00" * 1000


def make_clip(title: str = "Apollo 11 Launch", clip_id: str = "apollo-11", media_type: MediaType = MediaType.VIDEO) -> Clip:
    page_url = f"https://fake-footage.example/clips/{clip_id}"
    return Clip(
        source=FakeProvider.info.id,
        clip_id=clip_id,
        media_type=media_type,
        title=title,
        page_url=page_url,
        license=scripted_license(True, title=title, page_url=page_url),
    )


def make_target(url: str = MEDIA_URL, rendition_id: str = "orig.mp4", checksum: str | None = None, ext: str = "mp4") -> DownloadTarget:
    rendition = Rendition(id=rendition_id, url=url, container=ext, height=1080, checksum=checksum)
    return DownloadTarget(url=url, rendition=rendition, suggested_ext=ext)


def make_http() -> HttpClient:
    return HttpClient(create_client(Settings()), rng=random.Random(0))


def provider() -> FakeProvider:
    return FakeProvider(make_http(), Settings())
