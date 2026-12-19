"""Read one complete SERN packet through the existing native ESPHome API.

The caller supplies its exact HAOS-owned native action and monotonic clock.
Native responses carry existing SRD1 transport frames; there is no alternative
SERN application envelope, compact projection or automatic legacy fallback.
Parsing and transport integrity do not create identity or action authority.
"""
from __future__ import annotations

import base64
import binascii
import asyncio
import hashlib
import re
import struct
import zlib
from collections.abc import Awaitable, Callable

from .complete_state import MAX_BYTES, SernState, StateError, parse_complete_state

CHUNK = 224
HEADER = 16
MAX_PAGE_FRAMES = 14


async def read_native_state(
    call_page: Callable[[int, str], Awaitable[dict]],
    monotonic_ms: Callable[[], int],
    *,
    maximum: int = MAX_BYTES,
) -> SernState:
    """Retain all source bytes before parsing; reject the whole failed read.

    call_page must honor asyncio cancellation. Its native API key/channel does
    not create a Card, issuer, publication lease, data admission or authority.
    Serialize reads per target to avoid harmless cache replacement failures;
    content hashes prevent another read from splicing different same-CRC data.
    """
    if not callable(call_page) or not callable(monotonic_ms):
        raise StateError("exact_native_action_and_clock_required")
    if type(maximum) is not int or not 0 < maximum <= MAX_BYTES:
        raise StateError("body_limit")
    started = monotonic_ms()
    if type(started) is not int or started < 0:
        raise StateError("invalid_monotonic_clock")
    body = bytearray()
    total = seal = None
    first_part = 0
    expected_digest = ""
    previous = started
    loop = asyncio.get_running_loop()
    wall_started = loop.time()
    while total is None or len(body) < total:
        request_now = monotonic_ms()
        if type(request_now) is not int or request_now < previous:
            raise StateError("monotonic_clock_regressed")
        previous = request_now
        parts = (total + CHUNK - 1) // CHUNK if total is not None else 0
        window = 4000 + 20 * parts if total is not None and total > 16384 else 4000
        remaining = min(window - (request_now - started), window - 1000 * (loop.time() - wall_started))
        if remaining <= 0:
            raise StateError("whole_source_read_expired")
        try:
            response = await asyncio.wait_for(call_page(first_part, expected_digest), remaining / 1000)
        except TimeoutError as error:
            raise StateError("native_transport_call_expired") from error
        now = monotonic_ms()
        if type(now) is not int or now < previous:
            raise StateError("monotonic_clock_regressed")
        previous = now
        if type(response) is not dict or set(response) != {"frames", "packet_sha256"}:
            raise StateError("native_transport_response_invalid")
        digest = response["packet_sha256"]
        if type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise StateError("native_transport_content_pin_invalid")
        if expected_digest and expected_digest != digest:
            raise StateError("different_source_packet")
        expected_digest = digest
        frames = response["frames"]
        if type(frames) is not list or not 0 < len(frames) <= MAX_PAGE_FRAMES:
            raise StateError("native_transport_page_invalid")
        for encoded in frames:
            if type(encoded) is not str or not 0 < len(encoded) <= 320:
                raise StateError("native_transport_frame_invalid")
            try:
                frame = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error) as error:
                raise StateError("native_transport_base64_invalid") from error
            if base64.b64encode(frame).decode("ascii") != encoded:
                raise StateError("native_transport_base64_not_canonical")
            if not HEADER < len(frame) <= HEADER + CHUNK or frame[:4] != b"SRD\x01":
                raise StateError("existing_srd_frame_required")
            advertised, offset, crc = struct.unpack("<III", frame[4:HEADER])
            if total is None:
                if offset != 0 or not 0 < advertised <= maximum:
                    raise StateError("first_frame_or_body_limit_invalid")
                total, seal = advertised, crc
            if advertised != total or crc != seal or offset != len(body):
                raise StateError("different_or_noncontiguous_source_packet")
            if offset >= total or offset % CHUNK or len(frame) - HEADER != min(CHUNK, total - offset):
                raise StateError("existing_srd_geometry_invalid")
            parts = (total + CHUNK - 1) // CHUNK
            window = 4000 if total <= 16384 else 4000 + 20 * parts
            if max(now - started, 1000 * (loop.time() - wall_started)) > window:
                raise StateError("whole_source_read_expired")
            body.extend(frame[HEADER:])
            first_part += 1
        if len(body) == total:
            break
    raw = bytes(body)
    if len(raw) != total or zlib.crc32(raw) & 0xFFFFFFFF != seal:
        raise StateError("whole_source_integrity_failed")
    if hashlib.sha256(raw).hexdigest() != expected_digest:
        raise StateError("whole_source_content_pin_failed")
    return parse_complete_state(raw, maximum=maximum)
