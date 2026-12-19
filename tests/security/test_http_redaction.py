import logging
import random

import pytest
import respx

from openfootage.config import Settings
from openfootage.errors import ProviderError
from openfootage.http import HttpClient, Politeness, create_client

POLITE = Politeness(max_concurrency=1, min_interval_s=0.0, timeout_s=5.0)
SECRET_URL = "https://api.example.org/search?api_key=TOPSECRET&q=moon"


async def _noop_sleep(_: float) -> None:
    return None


def _http() -> HttpClient:
    return HttpClient(create_client(Settings()), rng=random.Random(0), sleep=_noop_sleep)


async def test_redacted_in_log_records(respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    respx_mock.get("https://api.example.org/search").respond(503)
    caplog.set_level(logging.DEBUG, logger="openfootage")
    with pytest.raises(ProviderError):
        await _http().get_json("p", POLITE, "https://api.example.org/search", params={"token": "ALSOSECRET", "q": "moon"})
    assert caplog.records
    for record in caplog.records:
        text = record.getMessage()
        assert "ALSOSECRET" not in text
        assert "TOPSECRET" not in text


async def test_redacted_in_exception_message(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://api.example.org/search").respond(404)
    with pytest.raises(ProviderError) as exc:
        await _http().get_json("p", POLITE, SECRET_URL)
    assert "TOPSECRET" not in exc.value.model_message()
    assert "TOPSECRET" not in str(exc.value)
    assert "REDACTED" in exc.value.model_message()
