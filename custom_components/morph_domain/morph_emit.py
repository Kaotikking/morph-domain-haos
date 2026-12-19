"""Serialize the provider's whole native Morph state as canonical SERN.

This is source serialization, not enrollment, transfer preparation, activation
or a custody receipt. The owning manager must select its real current record
under its existing lock before choosing any transport or destination.
"""
from __future__ import annotations

import json
from typing import Any

from .complete_state import CORES, MAX_BYTES, StateError, parse_complete_state
from .morph_state import CompleteMorphState
from ._vendor.morph_sdk.morph_core import validate_nine_core


def emit_complete_morph_state(source: dict[str, Any]) -> CompleteMorphState:
    """Preserve every Core field, including life and chronicle, without projection.

    The native SDK's storage schema marker stays in storage. The sole wire
    object has the existing nine Core names in their canonical order. No host
    generation, lineage, life clock, ownership or transfer field is changed.
    Oversize, malformed or lossy input is rejected as a whole.
    """
    native = validate_nine_core(source)
    try:
        raw = json.dumps(
            {name: native[name] for name in CORES},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8", errors="strict")
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise StateError("morph_state_not_serializable") from error
    if len(raw) > MAX_BYTES:
        raise StateError("body_limit")
    result = CompleteMorphState(parse_complete_state(raw))
    # Structural serialization cannot silently normalize data into a different
    # life, identity or learned history even when JSON and the SDK both accept.
    if result.sdk_state() != native:
        raise StateError("morph_state_serialization_changed_data")
    return result
