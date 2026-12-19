"""Build an MCP server over scripted providers, for in-memory client tests without network access."""

from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from importlib.metadata import EntryPoint
from typing import Final

from mcp.server import MCPServer

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import Rendition
from openfootage.providers.base import ProviderFactory
from openfootage.registry import Registry
from openfootage.server import build_server
from openfootage.service import FootageService
from tests.providers.fake_provider import Script, ScriptedItem, make_scripted_provider

MEDIA_URL: Final = "https://media.scripted.example/alpha/a1.mp4"


def no_eps() -> Iterable[EntryPoint]:
    return ()


def opener(*providers: ProviderFactory) -> Callable[[Settings], AbstractAsyncContextManager[FootageService]]:
    @asynccontextmanager
    async def open_service(settings: Settings) -> AsyncIterator[FootageService]:
        async with create_client(settings) as client:
            http = HttpClient(client)
            yield FootageService(Registry.load(http, settings, builtins=providers, entry_points=no_eps), http, settings)

    return open_service


def alpha_script() -> Script:
    items = [
        ScriptedItem(clip_id="a1", title="Apollo 11 launch", duration_s=30.0, height=1080),
        ScriptedItem(clip_id="a2", title="Apollo 11 landing", commercial=None),
        ScriptedItem(clip_id="a3", title="Apollo 11 crew", commercial=False),
    ]
    renditions = [Rendition(id="a1.mp4", url=MEDIA_URL, container="mp4", height=1080, bytes=1024)]
    return Script(items=items, renditions=renditions)


def make_server(*providers: ProviderFactory, settings: Settings | None = None) -> MCPServer[FootageService]:
    if not providers:
        providers = (make_scripted_provider("alpha", alpha_script()),)
    return build_server(settings or Settings(), open_service=opener(*providers))
