"""Validate complete SERN Morph state with the provider's own native SDK.

Install beside complete_state.py in the MorphDomain integration package. This
is an offline source candidate, not a registered endpoint or transfer action.
The schema marker is restored only in the SDK's in-memory domain object; it is
never added to the canonical nine-Core SERN packet. No custody is changed.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any

from .complete_state import CORES, SernState, StateError, parse_complete_state
from ._vendor.morph_sdk.morph_core import validate_nine_core, verify_successor


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain(child) for key, child in value.items()}
    if isinstance(value, tuple):
        return [_plain(child) for child in value]
    return value


@dataclass(frozen=True)
class CompleteMorphState:
    """Immutable complete wire state; SDK state is returned as a fresh copy."""
    packet: SernState

    def sdk_state(self) -> dict[str, Any]:
        return validate_nine_core({
            "schema": "serein.morph-nine-core.v1",
            **{name: _plain(self.packet.cores[name]) for name in CORES},
        })


def read_complete_morph_state(raw: bytes, *, predecessor: dict[str, Any]) -> CompleteMorphState:
    """Validate the exact entire successor against a real retained predecessor.

    The manager must separately bind the selected source, current frozen state,
    custody revision, authorized transfer and durable commit under its existing
    lock. This function grants none of those and accepts no compact fallback.
    Morph lineage generation stays in root.identity; host/custody generations
    are not inferred or substituted. Native SDK successor rules preserve the
    complete life, chronicle and identity rather than merging a few counters.
    """
    previous = validate_nine_core(predecessor)
    packet = parse_complete_state(raw)
    if any(not isinstance(packet.cores[name], Mapping) for name in CORES):
        raise StateError("complete_morph_core_objects_required")
    result = CompleteMorphState(packet)
    candidate = result.sdk_state()
    if candidate["root"]["identity"] != previous["root"]["identity"]:
        raise StateError("morph_identity_predecessor_mismatch")
    verify_successor(previous, candidate)
    return result
