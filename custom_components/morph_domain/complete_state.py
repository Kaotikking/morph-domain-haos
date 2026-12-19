"""Read the existing complete nine-Core SERN state without an outer envelope.

Local source candidate only. Parsing establishes no source authentication,
current generation, admission, command permission or Morph custody. This module
does not register an endpoint, accept a legacy packet, sign, emit or mutate state.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from types import MappingProxyType
from typing import Any, Mapping

CORES = ("platform", "root", "memory", "knowledge", "ui", "audio", "personality", "modular", "cloud")
MAX_BYTES = 131072
MAX_DEPTH = 17


class StateError(ValueError):
    """Complete SERN state failed bounded structural validation."""


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result or "\0" in key:
            raise StateError("duplicate_or_invalid_key")
        try:
            key.encode("utf-8", errors="strict")
        except UnicodeError as error:
            raise StateError("invalid_unicode_key") from error
        result[key] = value
    return result


def _constant(_: str) -> Any:
    raise StateError("non_finite_number")


def _freeze(value: Any, remaining: int) -> Any:
    if isinstance(value, dict):
        if remaining <= 0:
            raise StateError("nesting_limit")
        return MappingProxyType({key: _freeze(child, remaining - 1) for key, child in value.items()})
    if isinstance(value, list):
        if remaining <= 0:
            raise StateError("nesting_limit")
        return tuple(_freeze(child, remaining - 1) for child in value)
    if isinstance(value, float) and not math.isfinite(value):
        raise StateError("non_finite_number")
    if isinstance(value, str):
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeError as error:
            raise StateError("invalid_unicode_scalar") from error
    return value


@dataclass(frozen=True)
class SernState:
    """Exact immutable source bytes and the whole immutable parsed state."""
    raw: bytes
    sha256: str
    cores: Mapping[str, Any]


def parse_complete_state(raw: bytes, *, maximum: int = MAX_BYTES) -> SernState:
    """Preserve all source data; refuse an entire unsupported input."""
    if type(raw) is not bytes:
        raise StateError("immutable_bytes_required")
    if type(maximum) is not int or not 0 < maximum <= MAX_BYTES or not 0 < len(raw) <= maximum:
        raise StateError("body_limit")
    try:
        text = raw.decode("utf-8", errors="strict")
        source = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        if isinstance(error, StateError):
            raise
        raise StateError("invalid_json_or_utf8") from error
    if not isinstance(source, dict) or tuple(source) != CORES:
        raise StateError("exact_ordered_nine_cores_required")
    for core in CORES:
        if not isinstance(source[core], dict) and source[core] != "UNKNOWN":
            raise StateError("core_object_or_unknown_required")
    frozen = _freeze(source, MAX_DEPTH)
    return SernState(raw=raw, sha256=hashlib.sha256(raw).hexdigest(), cores=frozen)
