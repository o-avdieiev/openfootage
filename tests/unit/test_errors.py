import pytest
from pydantic import ValidationError

from openfootage.errors import ERROR_SPECS, ErrorCode, OpenFootageError, ProviderError, SourceWarning


def test_every_error_code_has_spec() -> None:
    assert set(ERROR_SPECS) == set(ErrorCode)
    for spec in ERROR_SPECS.values():
        assert spec.message.strip()


def test_error_message_renders_context() -> None:
    err = OpenFootageError(ErrorCode.UNKNOWN_SOURCE, source="vimeo")
    assert "vimeo" in err.model_message()
    assert err.code is ErrorCode.UNKNOWN_SOURCE
    assert err.source == "vimeo"
    status = ProviderError(ErrorCode.UPSTREAM_ERROR, source="nasa", detail="HTTP 500")
    assert "HTTP 500" in status.model_message()
    assert "nasa" in status.model_message()
    assert str(status) == status.model_message()


def test_error_message_missing_context_does_not_crash() -> None:
    err = OpenFootageError(ErrorCode.UPSTREAM_ERROR)
    assert err.model_message()


def test_error_message_is_redacted() -> None:
    err = ProviderError(ErrorCode.UPSTREAM_ERROR, source="x", detail="GET https://api.example.org/s?q=a&api_key=SECRET1 failed")
    message = err.model_message()
    assert "SECRET1" not in message
    assert "REDACTED" in message


def test_to_warning() -> None:
    warning = ProviderError(ErrorCode.UPSTREAM_TIMEOUT, source="nasa", seconds=8).to_warning()
    assert warning == SourceWarning(code=ErrorCode.UPSTREAM_TIMEOUT, source="nasa", message=warning.message)
    assert "8" in warning.message
    with pytest.raises(ValidationError):
        SourceWarning.model_validate({"code": "upstream_error", "source": None, "message": "m", "extra": 1})


def test_retryable_flags() -> None:
    assert ERROR_SPECS[ErrorCode.RATE_LIMITED].retryable
    assert not ERROR_SPECS[ErrorCode.INVALID_CURSOR].retryable


def test_error_retryable_property() -> None:
    assert OpenFootageError(ErrorCode.UPSTREAM_TIMEOUT, source="a").retryable
    assert not OpenFootageError(ErrorCode.UNKNOWN_SOURCE, source="a").retryable


def test_api_key_rejected_names_the_variable_not_the_key() -> None:
    err = ProviderError(ErrorCode.API_KEY_REJECTED, source="pexels", env_var="OPENFOOTAGE_PEXELS_API_KEY")
    assert err.model_message() == "Source 'pexels' rejected the API key in OPENFOOTAGE_PEXELS_API_KEY; check the key."
    assert not err.retryable
