"""Paired whole-state native transport and native Morph semantic read.

No endpoint, manager hook, service name or owner record is created here. The
existing owner must provide its exact native action under its own serialized
source selection. A successful read remains observation, never custody.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from .complete_state import StateError
from .native_readout import read_native_state
from .morph_state import CompleteMorphState, read_complete_morph_state
from ._vendor.morph_sdk.morph_core import validate_nine_core


async def read_native_morph(
    call_page: Callable[[int, str], Awaitable[dict]],
    monotonic_ms: Callable[[], int],
    *,
    predecessor: dict[str, Any],
    current_source: Callable[[], bool],
) -> CompleteMorphState:
    """Read the whole exact state, then apply actual provider SDK rules.

    current_source is the owner's real selected-source/revision check, not an
    API-key, digest or fixture grant. The caller must serialize its current
    selection across this read and keep native RPC cancellation cooperative.
    Store/activate/transfer operations remain outside this read-only function.
    """
    if not callable(current_source) or not current_source():
        raise StateError("current_native_morph_source_required")
    # Actual SDK validates and copies before any protected read. Another task
    # cannot mutate the supplied predecessor underneath subsequent awaits.
    previous = validate_nine_core(predecessor)

    async def selected_page(part: int, digest: str) -> dict:
        if not current_source():
            raise StateError("native_morph_source_changed")
        page = await call_page(part, digest)
        if not current_source():
            raise StateError("native_morph_source_changed")
        return page

    packet = await read_native_state(selected_page, monotonic_ms)
    if not current_source():
        raise StateError("native_morph_source_changed")
    result = read_complete_morph_state(packet.raw, predecessor=previous)
    if not current_source():
        raise StateError("native_morph_source_changed")
    return result


async def read_native_morph_snapshot(call_page,monotonic_ms,*,expected_snapshot,current_source):
    """Read exact full selected native state; this is never host admission."""
    from copy import deepcopy
    from .morph_snapshot_state import read_complete_morph_snapshot
    from ._vendor.morph_sdk.transfer import validate_snapshot
    if not callable(current_source) or not current_source():
        raise StateError("current_native_morph_source_required")
    expected=deepcopy(expected_snapshot)
    validate_snapshot(expected)
    async def selected_page(part,digest):
        if not current_source():raise StateError("native_morph_source_changed")
        page=await call_page(part,digest)
        if not current_source():raise StateError("native_morph_source_changed")
        return page
    packet=await read_native_state(selected_page,monotonic_ms)
    if not current_source():raise StateError("native_morph_source_changed")
    result=read_complete_morph_snapshot(packet.raw,expected_snapshot=expected)
    if not current_source():raise StateError("native_morph_source_changed")
    return result
