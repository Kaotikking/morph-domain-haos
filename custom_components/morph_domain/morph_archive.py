"""Read an exact existing owner archive prefix without copying or losing life.

These are existing native owner API receipts, not a second SERN packet format.
The caller owns the authenticated read channel and explicit local resource
budget. No call grants custody, publication, storage or action authority.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from copy import deepcopy
import hashlib
import hmac
import json
import re
from typing import Any

from .complete_state import StateError
from ._vendor.morph_sdk.transfer import sha256_json, validate_snapshot
from ._vendor.morph_sdk.morph_core import validate_nine_core


@dataclass(frozen=True)
class MorphChroniclePrefix:
    """Immutable source rows; consumers receive fresh native dictionaries."""
    morph_id: str
    host_generation: int
    snapshot_digest: str
    base_digest: str
    head_sha256: str
    encoded_rows: tuple[bytes, ...]

    def native_archive(self) -> dict[str, Any]:
        return {"schema": "serein.morph-chronicle-archive.v1",
                "base_digest": self.base_digest,
                "rows": [json.loads(row) for row in self.encoded_rows]}


async def read_chronicle_prefix(
    call_page: Callable[[int, int], Awaitable[dict[str, Any]]],
    current_snapshot: dict[str, Any],
    *, maximum_rows: int, maximum_bytes: int,
) -> MorphChroniclePrefix:
    """Recover the immutable prefix pinned by the actual owner checkpoint.

    A later append-only page head may advance. Every returned prefix row must
    still chain to the checkpoint's exact base/head and host generation. This
    does not label historical rows a fresh live observation or invent a TTL.
    """
    if (not callable(call_page) or type(maximum_rows) is not int or maximum_rows < 0
            or type(maximum_bytes) is not int or maximum_bytes <= 0):
        raise StateError("explicit_archive_read_and_budget_required")
    if type(current_snapshot) is not dict:
        raise StateError("exact_owner_snapshot_receipt_required")
    source = deepcopy(current_snapshot)
    receipt = source.pop("receipt_digest", None)
    if (source.get("schema") != "serein.morph-current-snapshot.v1"
            or type(receipt) is not str or not re.fullmatch(r"[0-9a-f]{64}", receipt)
            or not hmac.compare_digest(sha256_json(source), receipt)):
        raise StateError("exact_owner_snapshot_receipt_required")
    snapshot = source["snapshot"]
    if validate_snapshot(snapshot) != source["snapshot_digest"]:
        raise StateError("owner_snapshot_digest_conflict")
    core = validate_nine_core(snapshot["payload"]["morph_core"])
    morph_id, generation = source["morph_id"], source["generation"]
    if (type(morph_id) is not str or not morph_id or type(generation) is not int or generation < 0
            or core["root"]["identity"]["morph_id"] != morph_id
            or core["root"]["identity"]["device_birth_lineage"] != source["device_birth_lineage"]):
        raise StateError("archive_owner_identity_conflict")
    portable = core["memory"]["chronicle"]["events"]
    base = sha256_json(portable)
    marker = core["knowledge"]["learned"].get("chronicle_archive")
    if marker is None:
        count, expected_head = 0, base
    elif (type(marker) is dict and set(marker) == {"count", "head_sha256"}
          and type(marker["count"]) is int and marker["count"] > 0
          and type(marker["head_sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", marker["head_sha256"])):
        count, expected_head = marker["count"], marker["head_sha256"]
    else:
        raise StateError("invalid_archive_marker")
    if count > maximum_rows:
        raise StateError("archive_row_budget")
    seen = {event["event_id"] for event in portable}
    rows: list[bytes] = []
    previous, used = base, 0
    fields = {"schema", "morph_id", "generation", "snapshot_digest", "base_digest",
              "head_sha256", "total", "after_sequence", "next_sequence", "rows", "custody_changed"}
    while len(rows) < count:
        cursor, limit = len(rows), min(32, count-len(rows))
        page = await call_page(cursor, limit)
        if (type(page) is not dict or set(page) != fields
                or page["schema"] != "serein.morph-chronicle-page.v1"
                or page["morph_id"] != morph_id or type(page["generation"]) is not int
                or page["generation"] != generation or page["base_digest"] != base
                or page["custody_changed"] is not False
                or type(page["total"]) is not int or page["total"] < count
                or type(page["after_sequence"]) is not int or page["after_sequence"] != cursor
                or type(page["next_sequence"]) is not int or page["next_sequence"] != cursor+limit
                or type(page["rows"]) is not list or len(page["rows"]) != limit):
            raise StateError("archive_page_binding_conflict")
        for row in page["rows"]:
            if (type(row) is not dict or set(row) != {"sequence", "previous_digest", "digest", "event"}
                    or type(row["sequence"]) is not int or row["sequence"] != len(rows)+1
                    or row["previous_digest"] != previous or type(row["event"]) is not dict):
                raise StateError("archive_chain_conflict")
            event_id = row["event"].get("event_id")
            if type(event_id) is not str or not event_id or event_id in seen:
                raise StateError("archive_duplicate_event")
            try:
                # Match the actual provider's canonical chain exactly, while
                # refusing non-JSON/non-finite or lossy caller objects.
                event_json = json.dumps(row["event"], sort_keys=True, separators=(",", ":"), allow_nan=False)
                encoded = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
                if json.loads(encoded) != row:
                    raise StateError("archive_lossy_object")
            except (TypeError, ValueError, UnicodeError, RecursionError) as error:
                raise StateError("invalid_archive_event_json") from error
            digest = hashlib.sha256((previous+"\n"+event_json).encode()).hexdigest()
            if type(row["digest"]) is not str or not hmac.compare_digest(row["digest"], digest):
                raise StateError("archive_row_digest_conflict")
            used += len(encoded)
            if used > maximum_bytes:
                raise StateError("archive_byte_budget")
            rows.append(encoded)
            seen.add(event_id)
            previous = digest
    if not hmac.compare_digest(previous, expected_head):
        raise StateError("archive_checkpoint_head_conflict")
    return MorphChroniclePrefix(morph_id, generation, source["snapshot_digest"], base, previous, tuple(rows))
