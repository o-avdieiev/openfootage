"""Opaque pagination cursor across providers: per-provider consumed offsets bound to a query hash."""

import base64
import binascii
import hashlib
import json
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import Field, ValidationError

from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import SearchQuery, StrictModel

MAX_CURSOR_BYTES: Final = 2048
MAX_CONSECUTIVE_FAILS: Final = 2
# Unpadded base64 of MAX_CURSOR_BYTES bytes; a longer token would decode to more than the limit.
_MAX_TOKEN_CHARS: Final = -(-MAX_CURSOR_BYTES * 4 // 3)


class ProviderCursor(StrictModel):
    off: int = Field(ge=0)
    done: bool = False
    fails: int = Field(default=0, ge=0, le=MAX_CONSECUTIVE_FAILS)
    native: str | None = Field(default=None, max_length=512)


class CursorState(StrictModel):
    v: Literal[1]
    qh: str = Field(pattern=r"^[0-9a-f]{16}$")
    p: dict[str, ProviderCursor]


def normalise_query(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def query_hash(q: SearchQuery, sources: Sequence[str]) -> str:
    """Hash of everything that defines the result set: query, resolved sources, filters. Not ``limit`` or ``cursor``."""
    canonical = q.model_dump(mode="json", exclude={"query", "sources", "limit", "cursor"})
    canonical["query"] = normalise_query(q.query)
    canonical["sources"] = sorted(sources)
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return digest[:16]


def initial_state(q: SearchQuery, sources: Sequence[str]) -> CursorState:
    return CursorState(v=1, qh=query_hash(q, sources), p={source: ProviderCursor(off=0) for source in sources})


def encode(state: CursorState) -> str | None:
    """Encode as unpadded base64url JSON; ``None`` when every provider is done."""
    if all(provider.done for provider in state.p.values()):
        return None
    raw = state.model_dump_json().encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _invalid() -> OpenFootageError:
    return OpenFootageError(ErrorCode.INVALID_CURSOR)


def decode(token: str, *, expected_qh: str, sources: Collection[str], max_offsets: Mapping[str, int | None]) -> CursorState:
    if len(token) > _MAX_TOKEN_CHARS:
        raise _invalid()
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise _invalid() from None
    try:
        state = CursorState.model_validate_json(raw)
    except ValidationError:
        raise _invalid() from None
    if state.qh != expected_qh or set(state.p) != set(sources):
        raise _invalid()
    for name, provider in state.p.items():
        limit = max_offsets.get(name)
        if limit is not None and provider.off > limit:
            raise _invalid()
    # A cursor that already reached the failure limit is final, even if it claims otherwise.
    normalised = {
        name: provider.model_copy(update={"done": True}) if provider.fails >= MAX_CONSECUTIVE_FAILS else provider
        for name, provider in state.p.items()
    }
    return state.model_copy(update={"p": normalised})


@dataclass(frozen=True)
class Success:
    """A provider returned a page this round. ``consumed_flags`` align with its clips."""

    native_count: int
    size: int
    clip_count: int
    consumed_flags: Sequence[bool]
    exhausted: bool
    native_next: str | None


@dataclass(frozen=True)
class Failure:
    """A provider raised or timed out this round."""


@dataclass(frozen=True)
class Advance:
    state: CursorState
    gave_up: tuple[str, ...]
    empty_progress: tuple[str, ...]


def consumed_prefix(consumed_flags: Sequence[bool]) -> int:
    count = 0
    for flag in consumed_flags:
        if not flag:
            break
        count += 1
    return count


def _after_success(current: ProviderCursor, outcome: Success) -> ProviderCursor:
    # When the provider dropped items, the window cannot be mapped back onto native positions, so all of it is consumed.
    step = consumed_prefix(outcome.consumed_flags) if outcome.clip_count == outcome.native_count else outcome.native_count
    # The end of the native results only ends this provider once the whole window has been consumed; outranked
    # visible items at the tail of a final window are fetched again on the next page.
    done = (outcome.exhausted or outcome.native_count < outcome.size) and step >= outcome.native_count
    return ProviderCursor(off=current.off + step, done=done, fails=0, native=outcome.native_next)


def advance(state: CursorState, outcomes: Mapping[str, Success | Failure]) -> Advance:
    providers = dict(state.p)
    gave_up: list[str] = []
    empty_progress: list[str] = []
    for name in sorted(outcomes):
        current = providers[name]
        if current.done:
            continue
        outcome = outcomes[name]
        if isinstance(outcome, Success):
            providers[name] = _after_success(current, outcome)
            if outcome.native_count == 0 and not outcome.exhausted:
                empty_progress.append(name)
        else:
            fails = min(current.fails + 1, MAX_CONSECUTIVE_FAILS)
            done = fails >= MAX_CONSECUTIVE_FAILS
            providers[name] = current.model_copy(update={"fails": fails, "done": done})
            if done:
                gave_up.append(name)
    return Advance(state=state.model_copy(update={"p": providers}), gave_up=tuple(gave_up), empty_progress=tuple(empty_progress))


def page_window(off: int, size: int) -> list[tuple[int, int, slice]]:
    """Map an offset window onto at most two native pages of ``size`` items.

    Returns ``(page_number_1_based, page_size, slice)``; each slice selects the part of that page's items that belongs
    to the window, so concatenating the sliced pages yields the window in native order.
    """
    page, start = divmod(off, size)
    if start == 0:
        return [(page + 1, size, slice(0, size))]
    return [(page + 1, size, slice(start, size)), (page + 2, size, slice(0, start))]
