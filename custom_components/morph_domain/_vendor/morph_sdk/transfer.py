"""Authenticated, fail-closed Morph transfer ledger for HAOS.

The ledger owns authority transitions; the dashboard is only a mirror.  Android
retains its recovery copy until an authoritative status readback proves the
corresponding commit.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
from typing import Any

try:
    from .morph_core import (MorphCoreError, align_in_code_haven, awaken_inward_bloom, core_identity,
                             core_life, core_state, set_core_authority, validate_morph_core,
                             verify_successor)
except ImportError:  # Direct module loading in the focused contract tests.
    import importlib.util
    from pathlib import Path
    _core_spec = importlib.util.spec_from_file_location("morph_core", Path(__file__).with_name("morph_core.py"))
    _core_module = importlib.util.module_from_spec(_core_spec)
    _core_spec.loader.exec_module(_core_module)
    MorphCoreError = _core_module.MorphCoreError
    align_in_code_haven = _core_module.align_in_code_haven
    awaken_inward_bloom = _core_module.awaken_inward_bloom
    core_identity = _core_module.core_identity
    core_life = _core_module.core_life
    core_state = _core_module.core_state
    set_core_authority = _core_module.set_core_authority
    validate_morph_core = _core_module.validate_morph_core
    verify_successor = _core_module.verify_successor

API_SCHEMA = "serein.morph-transfer.v1"
LIFE_SCHEMA = "serein.android.morph-life-state.v1"
PORTABLE_LIFE_SCHEMA = "serein.morph-life-state.v2"
MORPH_CORE_LIFE_SCHEMA = "serein.morph-life-state.v3"
MORPH_CORE_MIGRATION_SCHEMA = "serein.morph-core-migration.v1"
NINE_CORE_ALIGNMENT_SCHEMA = "serein.morph-nine-core-alignment.v1"
MORPH_CORE_REPAIR_SCHEMA = "serein.morph-core-repair.v1"
INWARD_BLOOM_SCHEMA = "serein.inward-bloom.v1"
FIRST_WHOLE_MORPH_ID = "morph-child:37ca6f7dfd4fbba83f43ab4e88f8bf90"
MORPH_EVIDENCE_SCHEMA = "serein.morph-evidence-bundle.v1"
HOST_LEASE_SCHEMA = "serein.morph-host-lease.v1"
HOST_LEASE_REQUEST_SCHEMA = "serein.morph-host-lease-request.v1"
HOST_LEASE_RECEIPT_SCHEMA = "serein.morph-transport-receipt.v1"
HOST_STAGE_RECEIPT_SCHEMA = "serein.morph-destination-stage-receipt.v1"
HOST_RENDER_RECEIPT_SCHEMA = "serein.morph-render-receipt.v1"
HOST_RETURN_SCHEMA = "serein.morph-host-return.v1"
HOST_LEASE_MAX_TTL = timedelta(hours=24)
CANONICAL_FOUNDER_PRIMITIVES = {"PULSE": "WATER", "SPARK": "AIR"}
ENGINE_VERSION = "android-morph-life-engine.v1"
ESPHOME_ENGINE_VERSION = "esphome-morph-life-engine.v1"
ADMITTED_ENGINES = {ENGINE_VERSION, ESPHOME_ENGINE_VERSION}
ANDROID_EXTENSION_SCHEMA = "serein.android.morph-life-extension.v1"
STORE_KEY = "morph_domain.transfer"
LEGACY_STORE_KEY = "serein_gateway.morph_transfer"
STORE_VERSION = 1
DATA_KEY = "morph_domain_transfer"
MAX_SNAPSHOT_BYTES = 131072
PORTABLE_CHRONICLE_EVENT_LIMIT = 128
PORTABLE_SNAPSHOT_RESERVE_BYTES = 32768
LIFE_FIELDS = {"saved_epoch_seconds", "behavior", "arousal_q8", "security_q8",
               "curiosity_q8", "social_q8", "fatigue_q8", "food_q8", "water_q8",
               "play_q8", "rest_q8", "attention_q8", "memories"}
Q8_FIELDS = LIFE_FIELDS - {"saved_epoch_seconds", "behavior", "memories"}
BEHAVIORS = {"SETTLE", "INVESTIGATE", "PLAY", "DOZE", "FOOD", "WATER", "ATTEND"}
MEMORY_CODES = {"PLAY", "REST", "SOCIAL", "NOVEL"}
MEMORY_CAPACITY = 8
MEMORY_HORIZON_MS = 120000


class TransferError(ValueError):
    """A closed-contract transfer rejection."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _reconcile_retained_chronicle(current: dict[str, Any] | None, successor: dict[str, Any], *, merge_host_suffix: bool = False) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Preserve the owner archive; return detached data or reject before mutation.

    The Frame receives a portable snapshot, while the owner ledger may retain
    archive rows. Existing archive semantics bind their chain to the portable
    base. Only the existing host-return path may stage its exact verified
    portable suffix through the owner's archive writer. Generic inbound keeps
    the merge hold because its known client requires matching digest receipts.
    This does not authenticate a Frame or admit a transfer road.
    """
    result = deepcopy(successor)
    new_core = result.get("payload", {}).get("morph_core", {})
    is_nine = isinstance(new_core, dict) and new_core.get("schema") == "serein.morph-nine-core.v1"
    new_marker = new_core.get("knowledge", {}).get("learned", {}).get("chronicle_archive") if is_nine else None
    if current is None:
        if new_marker is not None:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "snapshot references an archive absent from the ledger")
        return result, None
    previous = current.get("snapshot")
    if not isinstance(previous, dict) or not hmac.compare_digest(validate_snapshot(previous), str(current.get("snapshot_digest"))):
        raise TransferError("SNAPSHOT_CONFLICT", "retained predecessor snapshot differs")
    old_core = previous.get("payload", {}).get("morph_core", {})
    old_nine = isinstance(old_core, dict) and old_core.get("schema") == "serein.morph-nine-core.v1"
    old_marker = old_core.get("knowledge", {}).get("learned", {}).get("chronicle_archive") if old_nine else None
    habitat = current.get("habitat")
    if habitat is not None and not isinstance(habitat, dict):
        raise TransferError("ARCHIVE_INTEGRITY_FAILED", "retained habitat is invalid")
    copied_habitat = deepcopy(habitat)
    # Retaining the owner's habitat must not silently contradict the incoming
    # nine-Core location. A real place transition requires owner reconciliation.
    if (habitat is not None and "place" in habitat and is_nine and
        habitat["place"] != new_core["cloud"]["place"]):
        raise TransferError("HABITAT_RECONCILIATION_REQUIRED", "retained habitat and successor place differ")
    archive = habitat.get("chronicle_archive") if habitat is not None else None
    if old_marker is None and archive is None:
        if new_marker is not None:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "successor introduced an unbound archive marker")
        return result, copied_habitat
    if not old_nine or not is_nine or not isinstance(archive, dict):
        raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive has no matching nine-Core state")
    old_events = old_core["memory"]["chronicle"]["events"]
    new_events = new_core["memory"]["chronicle"]["events"]
    base = sha256_json(old_events)
    rows = archive.get("rows")
    if archive.get("schema") != "serein.morph-chronicle-archive.v1" or archive.get("base_digest") != base or not isinstance(rows, list):
        raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive base or rows differ")
    previous_digest = base
    seen = {event["event_id"] for event in old_events}
    event_probe = deepcopy(old_core)
    event_probe["memory"]["chronicle"]["events"] = []
    for sequence, row in enumerate(rows, 1):
        if not isinstance(row, dict) or type(row.get("sequence")) is not int or row["sequence"] != sequence:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive sequence differs")
        event = row.get("event")
        if not isinstance(event, dict) or not isinstance(event.get("event_id"), str) or not event["event_id"] or event["event_id"] in seen:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive event is missing or duplicated")
        event_probe["memory"]["chronicle"]["events"] = [event]
        try:
            validate_morph_core(event_probe)
        except MorphCoreError as err:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive event violates the owner Core schema") from err
        digest = hashlib.sha256((previous_digest + "\n" + canonical_json(event)).encode()).hexdigest()
        if row.get("previous_digest") != previous_digest or row.get("digest") != digest:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive chain differs")
        seen.add(event["event_id"])
        previous_digest = digest
    expected_marker = {"count": len(rows), "head_sha256": previous_digest} if rows else None
    if (old_marker != expected_marker or new_marker != old_marker or
        (old_marker is not None and (not isinstance(old_marker, dict) or type(old_marker.get("count")) is not int)) or
        (new_marker is not None and (not isinstance(new_marker, dict) or type(new_marker.get("count")) is not int))):
        raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive marker differs")
    if new_events[:len(old_events)] != old_events:
        raise TransferError("CHRONICLE_REWRITE", "portable chronicle predecessor changed")
    appended = new_events[len(old_events):]
    if any(event.get("event_id") in seen for event in appended):
        raise TransferError("REPLAY_CONFLICT", "successor duplicates an archived event")
    if appended and not merge_host_suffix:
        raise TransferError("ARCHIVE_MERGE_UNPROVEN", "portable append conflicts with the retained archive base")
    if appended:
        prior_rows = deepcopy(copied_habitat["chronicle_archive"]["rows"])
        new_core["memory"]["chronicle"]["events"] = deepcopy(old_events)
        detached = {"snapshot": result, "habitat": copied_habitat}
        for event in appended:
            append_nine_core_event(detached, event)
        merged = copied_habitat["chronicle_archive"]
        if (merged.get("base_digest") != base or merged["rows"][:len(prior_rows)] != prior_rows or
                [row.get("event") for row in merged["rows"][len(prior_rows):]] != appended):
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "host suffix reconciliation differs")
        try:
            verify_successor(old_core, new_core)
        except MorphCoreError as err:
            raise TransferError(err.code, str(err)) from err
        result["sha256"] = sha256_json(result["payload"])
        validate_snapshot(result)
    return result, copied_habitat

def validate_retained_chronicle_archive(snapshot: dict[str, Any], habitat: Any) -> None:
    """Read-only compatibility entry to the one retained owner reconciler."""
    _reconcile_retained_chronicle(
        {"snapshot": snapshot, "snapshot_digest": validate_snapshot(snapshot), "habitat": habitat},
        snapshot,
    )


def append_nine_core_event(morph: dict[str, Any], event: dict[str, Any]) -> None:
    """Append once, retaining later history in the sole HAOS Morph ledger."""
    core = morph["snapshot"]["payload"]["morph_core"]
    if core.get("schema") != "serein.morph-nine-core.v1":
        core["chronicle"]["events"].append(deepcopy(event))
        return
    events = core["memory"]["chronicle"]["events"]
    learned = core["knowledge"]["learned"]
    habitat = morph.setdefault("habitat", {})
    archive = habitat.get("chronicle_archive")
    marker = learned.get("chronicle_archive")
    projected = deepcopy(morph["snapshot"])
    projected["payload"]["morph_core"]["memory"]["chronicle"]["events"].append(deepcopy(event))
    if (archive is None and marker is None and len(events) < PORTABLE_CHRONICLE_EVENT_LIMIT
            and len(canonical_json(projected).encode())
            <= MAX_SNAPSHOT_BYTES - PORTABLE_SNAPSHOT_RESERVE_BYTES):
        if any(row.get("event_id") == event.get("event_id") for row in events):
            raise TransferError("REPLAY_CONFLICT", "chronicle event id already exists")
        events.append(deepcopy(event))
        return
    base_digest = sha256_json(events)
    if archive is None:
        if marker is not None:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive history is missing")
        archive = {"schema": "serein.morph-chronicle-archive.v1", "base_digest": base_digest, "rows": []}
        habitat["chronicle_archive"] = archive
    if archive.get("schema") != "serein.morph-chronicle-archive.v1" or archive.get("base_digest") != base_digest:
        raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive base differs from portable life")
    rows = archive.get("rows")
    if not isinstance(rows, list):
        raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive rows are invalid")
    previous = base_digest
    seen = {row["event_id"] for row in events}
    for sequence, row in enumerate(rows, 1):
        payload = row.get("event")
        if not isinstance(payload, dict) or payload.get("event_id") in seen:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive event is invalid")
        digest = hashlib.sha256((previous + "\n" + canonical_json(payload)).encode()).hexdigest()
        if row.get("sequence") != sequence or row.get("previous_digest") != previous or row.get("digest") != digest:
            raise TransferError("ARCHIVE_INTEGRITY_FAILED", "archive chain is invalid")
        seen.add(payload["event_id"])
        previous = digest
    if marker != ({"count": len(rows), "head_sha256": previous} if rows else None):
        raise TransferError("ARCHIVE_INTEGRITY_FAILED", "portable archive marker differs")
    if event.get("event_id") in seen:
        raise TransferError("REPLAY_CONFLICT", "chronicle event id already exists")
    digest = hashlib.sha256((previous + "\n" + canonical_json(event)).encode()).hexdigest()
    rows.append({"sequence": len(rows) + 1, "event": deepcopy(event),
                 "previous_digest": previous, "digest": digest})
    learned["chronicle_archive"] = {"count": len(rows), "head_sha256": digest}


def _exact(value: dict[str, Any], fields: set[str], name: str) -> None:
    if set(value) != fields:
        raise TransferError("INVALID_SCHEMA", f"{name} fields are not exact")


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as err:
        raise TransferError("INVALID_TIME", "timestamp is invalid") from err
    if parsed.tzinfo is None:
        raise TransferError("INVALID_TIME", "timestamp requires timezone")
    return parsed.astimezone(UTC)


def validate_snapshot(snapshot: dict[str, Any]) -> str:
    _exact(snapshot, {"schema", "payload", "sha256"}, "life snapshot")
    if snapshot["schema"] not in {LIFE_SCHEMA, PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA}:
        raise TransferError("INCOMPATIBLE_LIFE_SCHEMA", "life schema is not admitted")
    encoded = canonical_json(snapshot)
    if len(encoded.encode()) > MAX_SNAPSHOT_BYTES:
        raise TransferError("SNAPSHOT_TOO_LARGE", "life snapshot exceeds limit")
    payload = snapshot["payload"]
    if not isinstance(payload, dict):
        raise TransferError("INVALID_LIFE_STATE", "life payload must be an object")
    expected_fields = LIFE_FIELDS if snapshot["schema"] == LIFE_SCHEMA else LIFE_FIELDS | {"engine_extension"}
    if snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA:
        expected_fields |= {"morph_core"}
    _exact(payload, expected_fields, "life payload")
    if snapshot["schema"] in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA}:
        extension = payload["engine_extension"]
        if not isinstance(extension, dict):
            raise TransferError("INVALID_ENGINE_EXTENSION", "engine extension must be an object")
        _exact(extension, {"schema", "payload", "sha256"}, "engine extension")
        if not isinstance(extension["schema"], str) or not extension["schema"]:
            raise TransferError("INVALID_ENGINE_EXTENSION", "engine extension schema is required")
        if not isinstance(extension["payload"], dict):
            raise TransferError("INVALID_ENGINE_EXTENSION", "engine extension payload must be an object")
        extension_digest = sha256_json(extension["payload"])
        if not hmac.compare_digest(str(extension["sha256"]), extension_digest):
            raise TransferError("ENGINE_EXTENSION_DIGEST_MISMATCH", "engine extension digest mismatch")
    if snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA:
        try:
            core = validate_morph_core(payload["morph_core"])
        except MorphCoreError as err:
            raise TransferError(err.code, str(err)) from err
    if type(payload["saved_epoch_seconds"]) is not int or payload["saved_epoch_seconds"] <= 0:
        raise TransferError("INVALID_LIFE_STATE", "saved epoch must be positive")
    if payload["behavior"] not in BEHAVIORS:
        raise TransferError("INVALID_LIFE_STATE", "behavior is not admitted")
    for field in Q8_FIELDS:
        if type(payload[field]) is not int or not 0 <= payload[field] <= 255:
            raise TransferError("INVALID_LIFE_STATE", f"{field} must be an integer from 0 to 255")
    if snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA:
        expected_needs = {
            "attention": payload["attention_q8"],
            "energy": 255 - payload["fatigue_q8"],
            "food": payload["food_q8"],
            "play": payload["play_q8"],
            "rest": payload["rest_q8"],
            "water": payload["water_q8"],
        }
        state = core_state(core)
        if state["needs_q8"] != expected_needs or state["mood"] != payload["behavior"].lower():
            raise TransferError("MORPH_CORE_STATE_CONFLICT", "Morph Core state differs from portable life state")
    memories = payload["memories"]
    if not isinstance(memories, list) or len(memories) > MEMORY_CAPACITY:
        raise TransferError("INVALID_LIFE_STATE", "memory collection exceeds admitted capacity")
    for memory in memories:
        if not isinstance(memory, dict):
            raise TransferError("INVALID_LIFE_STATE", "memory must be an object")
        _exact(memory, {"code", "age_ms", "weight"}, "memory")
        if memory["code"] not in MEMORY_CODES:
            raise TransferError("INVALID_LIFE_STATE", "memory code is not admitted")
        if type(memory["age_ms"]) is not int or not 0 <= memory["age_ms"] <= MEMORY_HORIZON_MS:
            raise TransferError("INVALID_LIFE_STATE", "memory age exceeds admitted horizon")
        if type(memory["weight"]) is not int or not 0 <= memory["weight"] <= 255:
            raise TransferError("INVALID_LIFE_STATE", "memory weight must be an integer from 0 to 255")
    expected = sha256_json(payload)
    if not hmac.compare_digest(str(snapshot["sha256"]), expected):
        raise TransferError("DIGEST_MISMATCH", "life snapshot digest mismatch")
    return hashlib.sha256(encoded.encode()).hexdigest()


def refresh_snapshot(morph: dict[str, Any]) -> None:
    """Rebind a locally mutated snapshot and require it to remain admissible."""
    snapshot = morph["snapshot"]
    snapshot["sha256"] = sha256_json(snapshot["payload"])
    morph["snapshot_digest"] = validate_snapshot(snapshot)


def _host_return_time_allowed(event, server_now, policy):
    """Default conservative zero-skew; policy must be a trusted local binding."""
    if policy is None:
        return event <= server_now
    if not callable(policy):
        raise TransferError("INVALID_TIME_POLICY", "time policy is not callable")
    try:
        allowed = policy(event, server_now)
    except Exception as err:
        raise TransferError("INVALID_TIME_POLICY", "time policy failed") from err
    if type(allowed) is not bool:
        raise TransferError("INVALID_TIME_POLICY", "time policy must return an exact boolean")
    return allowed

def _frame_extension_successor(previous, successor, founder_id, engine_version):
    """Known Frame profile only; unknown content remains byte-value identical."""
    if sha256_json(previous) == sha256_json(successor):
        return
    known = {"serein.esphome.spark-life-extension.v1": "AIR",
             "serein.esphome.sentinel-life-extension.v1": "EARTH"}
    if not isinstance(previous, dict) or not isinstance(successor, dict):
        raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "extension envelope changed")
    schema = previous.get("schema")
    if schema not in known or successor.get("schema") != schema:
        raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "unknown or changed extension profile")
    expected_founder = "SPARK" if known[schema] == "AIR" else "SENTINEL"
    if founder_id != expected_founder or engine_version != ESPHOME_ENGINE_VERSION:
        raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "Frame profile is not bound to retained founder and engine")
    old, new = previous.get("payload"), successor.get("payload")
    if not isinstance(old, dict) or not isinstance(new, dict):
        raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "extension payload is not an object")
    modeled = {"birth_epoch", "care_counts", "development_q8", "elemental_mastery_q16",
               "expression_stage", "founder_encounters", "founder_seen_mask",
               "growth_q16", "world_location"}
    if sha256_json({k:v for k,v in old.items() if k not in modeled}) != sha256_json({k:v for k,v in new.items() if k not in modeled}):
        raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "unmodeled extension fields changed")
    if any(k not in new for k in old):
        raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "extension fields removed")
    def integer(obj, key, upper, lower=0):
        value = obj[key]
        if type(value) is not int or value < lower or value > upper:
            raise TransferError("INVALID_ENGINE_EXTENSION", f"{key} is invalid for the Frame profile")
        return value
    def nondecreasing(key, upper):
        if key in old or key in new:
            after = integer(new, key, upper)
            before = integer(old, key, upper) if key in old else 0
            if after < before:
                raise TransferError("LIFE_REGRESSION", f"engine extension {key} regressed")
    nondecreasing("growth_q16", 65535)
    nondecreasing("founder_encounters", 4294967295)
    if "birth_epoch" in old or "birth_epoch" in new:
        after = integer(new, "birth_epoch", 4294967295)
        before = integer(old, "birth_epoch", 4294967295) if "birth_epoch" in old else 0
        if before != 0 and after != before:
            raise TransferError("IDENTITY_CONFLICT", "Frame birth epoch changed")
    if "development_q8" in new:
        integer(new, "development_q8", 255)
    if "world_location" in new:
        integer(new, "world_location", 2147483647, -2147483648)
    if "founder_seen_mask" in old or "founder_seen_mask" in new:
        after = integer(new, "founder_seen_mask", 4294967295)
        before = integer(old, "founder_seen_mask", 4294967295) if "founder_seen_mask" in old else 0
        if before & ~after:
            raise TransferError("LIFE_REGRESSION", "founder seen mask lost evidence")
    if "expression_stage" in old or "expression_stage" in new:
        after = integer(new, "expression_stage", 255)
        before = integer(old, "expression_stage", 255) if "expression_stage" in old else 255
        if after not in {0,1,2,3,4,255} or before not in {0,1,2,3,4,255}:
            raise TransferError("INVALID_ENGINE_EXTENSION", "unknown Frame expression stage")
        if before != 255 and (after == 255 or after < before):
            raise TransferError("LIFE_REGRESSION", "Frame expression stage regressed")
    for field in ("care_counts", "elemental_mastery_q16"):
        if field not in old and field not in new:
            continue
        before, after = old.get(field, {}), new.get(field)
        if not isinstance(before, dict) or not isinstance(after, dict):
            raise TransferError("INVALID_ENGINE_EXTENSION", f"{field} must be a map")
        permitted = {"feed", "water", "play", "rest"} if field == "care_counts" else {known[schema]}
        if sha256_json({k:v for k,v in before.items() if k not in permitted}) != sha256_json({k:v for k,v in after.items() if k not in permitted}):
            raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", f"unmodeled {field} changed")
        for key in permitted:
            if key in before and key not in after:
                raise TransferError("LIFE_REGRESSION", f"{field}.{key} removed")
            if key in after:
                upper = 4294967295 if field == "care_counts" else 65535
                next_value = integer(after, key, upper)
                prior_value = integer(before, key, upper) if key in before else 0
                if next_value < prior_value:
                    raise TransferError("LIFE_REGRESSION", f"{field}.{key} regressed")

def _frame_extension_core_consistency(previous, successor):
    """Changed modeled history must survive the existing core projection."""
    if (previous.get("schema") != MORPH_CORE_LIFE_SCHEMA
            or successor.get("schema") != MORPH_CORE_LIFE_SCHEMA):
        return
    a = previous["payload"]["engine_extension"]
    b = successor["payload"]["engine_extension"]
    schema = a.get("schema")
    if schema not in {"serein.esphome.spark-life-extension.v1",
                      "serein.esphome.sentinel-life-extension.v1"}:
        return
    old, new = a["payload"], b["payload"]
    core = successor["payload"]["morph_core"]
    life = core["memory"]["life"] if core.get("schema") == "serein.morph-nine-core.v1" else core["life"]
    if old.get("growth_q16") != new.get("growth_q16") and "growth_q16" in new:
        if life["growth_q16"] < new["growth_q16"]:
            raise TransferError("LIFE_REGRESSION", "growth extension not retained in Morph Core")
    for field, target in (("care_counts", "care_counts"), ("elemental_mastery_q16", "elemental_mastery_q16")):
        before, after = old.get(field, {}), new.get(field, {})
        for key, value in after.items():
            if key not in before or before[key] != value:
                core_key = key.lower() if field == "elemental_mastery_q16" else key
                if life[target].get(core_key, -1) < value:
                    raise TransferError("LIFE_REGRESSION", f"{field}.{key} not retained in Morph Core")
    if old.get("founder_encounters") != new.get("founder_encounters") and "founder_encounters" in new:
        if life["relationship_counts"].get("founder_encounters", -1) < new["founder_encounters"]:
            raise TransferError("LIFE_REGRESSION", "founder encounters not retained in Morph Core")

@dataclass
class MorphTransferLedger:
    data: dict[str, Any]

    @classmethod
    def empty(cls) -> "MorphTransferLedger":
        return cls({"schema": API_SCHEMA, "morphs": {}, "operations": {}})

    def prepare_inbound(self, request: dict[str, Any], now: datetime) -> dict[str, Any]:
        fields = {"schema", "transfer_id", "morph_id", "founder_id", "device_birth_lineage",
                  "source_frame", "target_frame", "generation", "predecessor_generation",
                  "created_at", "expires_at", "engine_version", "genome", "genome_sha256", "snapshot"}
        _exact(request, fields, "prepare request")
        if request["schema"] != API_SCHEMA or request["target_frame"] != "HAOS":
            raise TransferError("INVALID_TARGET", "request is not HAOS transfer v1")
        if request["engine_version"] not in ADMITTED_ENGINES:
            raise TransferError("INCOMPATIBLE_ENGINE", "life engine is not admitted")
        if request["engine_version"] == ESPHOME_ENGINE_VERSION and request["snapshot"]["schema"] not in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA}:
            raise TransferError("INCOMPATIBLE_LIFE_SCHEMA", "ESPHome requires the portable life schema")
        generation, predecessor = request["generation"], request["predecessor_generation"]
        if type(generation) is not int or type(predecessor) is not int or generation <= 0 or predecessor < 0:
            raise TransferError("GENERATION_CONFLICT", "generation values must be positive integers")
        if generation != predecessor + 1:
            raise TransferError("GENERATION_CONFLICT", "generation must immediately succeed predecessor")
        created, expires = _parse_time(request["created_at"]), _parse_time(request["expires_at"])
        if expires <= now.astimezone(UTC) or expires <= created:
            raise TransferError("EXPIRED", "transfer offer expired")
        digest = validate_snapshot(request["snapshot"])
        if request["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
            extension = request["snapshot"]["payload"]["engine_extension"]
            if request["engine_version"] == ENGINE_VERSION:
                if extension["schema"] != ANDROID_EXTENSION_SCHEMA or extension["payload"] != {}:
                    raise TransferError("INVALID_ENGINE_EXTENSION", "Android Morph Core extension must use the exact empty v1 envelope")
        if request["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
            identity = core_identity(request["snapshot"]["payload"]["morph_core"])
            if (identity["morph_id"] != request["morph_id"]
                    or identity["device_birth_lineage"] != request["device_birth_lineage"]):
                raise TransferError("IDENTITY_CONFLICT", "Morph Core identity differs from transfer envelope")
        if not isinstance(request["genome"], str) or not request["genome"]:
            raise TransferError("INVALID_GENOME", "canonical genome is required")
        genome_digest = hashlib.sha256(request["genome"].encode()).hexdigest()
        if not hmac.compare_digest(str(request["genome_sha256"]), genome_digest):
            raise TransferError("GENOME_DIGEST_MISMATCH", "genome digest mismatch")
        transfer_id, morph_id = str(request["transfer_id"]), str(request["morph_id"])
        existing = self.data["operations"].get(transfer_id)
        fingerprint = sha256_json(request)
        if existing:
            if existing["request_fingerprint"] != fingerprint:
                raise TransferError("REPLAY_CONFLICT", "transfer id payload changed")
            return self.status(transfer_id)
        current = self.data["morphs"].get(morph_id)
        if current is None and predecessor != 0:
            raise TransferError("GENERATION_CONFLICT", "first admitted generation must succeed zero")
        if current and current["authority"] != request["source_frame"]:
            raise TransferError("AUTHORITY_CONFLICT", "source does not own current generation")
        if current and current["generation"] != request["predecessor_generation"]:
            raise TransferError("GENERATION_CONFLICT", "predecessor does not match")
        if current:
            self._verify_identity(current, request)
            old_snapshot, new_snapshot = current["snapshot"], request["snapshot"]
            if current.get("engine_version") == ESPHOME_ENGINE_VERSION:
                if request["engine_version"] != ESPHOME_ENGINE_VERSION:
                    raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "Frame engine changed without migration")
                if old_snapshot["schema"] in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA} and new_snapshot["schema"] in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA}:
                    _frame_extension_successor(old_snapshot["payload"]["engine_extension"],
                                               new_snapshot["payload"]["engine_extension"],
                                               current.get("founder_id"), current.get("engine_version"))
                    _frame_extension_core_consistency(old_snapshot, new_snapshot)
            if old_snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA and new_snapshot["schema"] != MORPH_CORE_LIFE_SCHEMA:
                raise TransferError("LIFE_SCHEMA_DOWNGRADE", "Morph Core v3 cannot downgrade")
            if old_snapshot["schema"] != MORPH_CORE_LIFE_SCHEMA and new_snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA:
                raise TransferError("MORPH_CORE_MIGRATION_REQUIRED", "legacy life requires an attributable migration record")
            if old_snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA and new_snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA:
                if (old_snapshot["payload"]["morph_core"].get("schema") == "serein.morph-nine-core.v1"
                        and new_snapshot["payload"]["morph_core"].get("schema") != "serein.morph-nine-core.v1"):
                    raise TransferError("LIFE_SCHEMA_DOWNGRADE", "nine-Core Morph state cannot downgrade")
                try:
                    verify_successor(old_snapshot["payload"]["morph_core"], new_snapshot["payload"]["morph_core"])
                except MorphCoreError as err:
                    raise TransferError(err.code, str(err)) from err
        _reconcile_retained_chronicle(current, request["snapshot"])
        op = deepcopy(request)
        op.update({"state": "PREPARED", "snapshot_digest": digest,
                   "request_fingerprint": fingerprint, "authority": request["source_frame"],
                   "prepared_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")})
        self.data["operations"][transfer_id] = op
        return self.status(transfer_id)

    def commit_inbound(self, transfer_id: str, snapshot_digest: str, now: datetime) -> dict[str, Any]:
        staged = MorphTransferLedger(deepcopy(self.data))
        try:
            result = staged._commit_inbound_staged(transfer_id, snapshot_digest, now)
        except TransferError as err:
            # Preserve the donor's intentional expired-operation status update;
            # no alignment, Morph or other operation is published on failure.
            original = self.data.get("operations", {}).get(transfer_id)
            checked = staged.data.get("operations", {}).get(transfer_id)
            if (err.code == "EXPIRED" and original and checked and
                    original.get("state") == "PREPARED" and checked.get("state") == "EXPIRED"):
                original["state"] = "EXPIRED"
            raise
        self.data.clear()
        self.data.update(staged.data)
        return result

    def _commit_inbound_staged(self, transfer_id: str, snapshot_digest: str, now: datetime) -> dict[str, Any]:
        op = self._op(transfer_id)
        fields = {"schema", "transfer_id", "morph_id", "founder_id", "device_birth_lineage",
                  "source_frame", "target_frame", "generation", "predecessor_generation",
                  "created_at", "expires_at", "engine_version", "genome", "genome_sha256", "snapshot"}
        retained = {field: op.get(field) for field in fields}
        if (retained["transfer_id"] != transfer_id or
            sha256_json(retained) != op.get("request_fingerprint") or
            validate_snapshot(op["snapshot"]) != op.get("snapshot_digest")):
            raise TransferError("REPLAY_CONFLICT", "retained inbound request changed")
        if op["snapshot_digest"] != snapshot_digest:
            raise TransferError("DIGEST_MISMATCH", "commit digest differs")
        if op["state"] == "ACTIVE_HAOS":
            return self.status(transfer_id)
        if op["state"] != "PREPARED":
            raise TransferError("INVALID_STATE", "operation cannot commit inbound")
        if _parse_time(op["expires_at"]) <= now.astimezone(UTC):
            op["state"] = "EXPIRED"
            raise TransferError("EXPIRED", "transfer offer expired")
        current = self.data["morphs"].get(op["morph_id"])
        if current:
            if current["authority"] != op["source_frame"]:
                raise TransferError("AUTHORITY_CONFLICT", "active authority changed")
            if current["generation"] != op["predecessor_generation"]:
                raise TransferError("GENERATION_CONFLICT", "predecessor changed before commit")
            self._verify_identity(current, op)
            old_snapshot, new_snapshot = current["snapshot"], op["snapshot"]
            if current.get("engine_version") == ESPHOME_ENGINE_VERSION:
                if op["engine_version"] != ESPHOME_ENGINE_VERSION:
                    raise TransferError("ENGINE_EXTENSION_SUCCESSOR_UNPROVEN", "Frame engine changed without migration")
                if old_snapshot["schema"] in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA} and new_snapshot["schema"] in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA}:
                    _frame_extension_successor(old_snapshot["payload"]["engine_extension"],
                                               new_snapshot["payload"]["engine_extension"],
                                               current.get("founder_id"), current.get("engine_version"))
                    _frame_extension_core_consistency(old_snapshot, new_snapshot)
            if old_snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA and new_snapshot["schema"] != MORPH_CORE_LIFE_SCHEMA:
                raise TransferError("LIFE_SCHEMA_DOWNGRADE", "Morph Core v3 cannot downgrade")
            if old_snapshot["schema"] != MORPH_CORE_LIFE_SCHEMA and new_snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA:
                raise TransferError("MORPH_CORE_MIGRATION_REQUIRED", "legacy life requires an attributable migration record")
            if old_snapshot["schema"] == MORPH_CORE_LIFE_SCHEMA:
                if (old_snapshot["payload"]["morph_core"].get("schema") == "serein.morph-nine-core.v1"
                        and new_snapshot["payload"]["morph_core"].get("schema") != "serein.morph-nine-core.v1"):
                    raise TransferError("LIFE_SCHEMA_DOWNGRADE", "nine-Core Morph state cannot downgrade")
                try:
                    verify_successor(old_snapshot["payload"]["morph_core"], new_snapshot["payload"]["morph_core"])
                except MorphCoreError as err:
                    raise TransferError(err.code, str(err)) from err
        elif op["predecessor_generation"] != 0:
            raise TransferError("GENERATION_CONFLICT", "first admitted generation must succeed zero")
        retained_snapshot, retained_habitat = _reconcile_retained_chronicle(current, op["snapshot"])
        # Preserve opaque owner metadata without reinterpreting it; the explicit
        # transfer fields below remain the only source of custody authority.
        retained_metadata = deepcopy(current) if current is not None else {}
        self.data["morphs"][op["morph_id"]] = {
            **retained_metadata,
            "morph_id": op["morph_id"], "founder_id": op["founder_id"],
            "device_birth_lineage": op["device_birth_lineage"], "generation": op["generation"],
            "authority": "HAOS", "engine_state": "ACTIVE_DEFERRED_TICK",
            "engine_version": op["engine_version"], "snapshot": retained_snapshot,
            "genome": op["genome"], "genome_sha256": op["genome_sha256"],
            "snapshot_digest": validate_snapshot(retained_snapshot), "source_frame": op["source_frame"],
            "committed_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")}
        morph = self.data["morphs"][op["morph_id"]]
        if retained_habitat is not None:
            morph["habitat"] = retained_habitat
        if current is not None and "presentation" in current:
            morph["presentation"] = deepcopy(current["presentation"])
        core = morph["snapshot"].get("payload", {}).get("morph_core")
        if (morph["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA
                and isinstance(core, dict) and core.get("schema") == "serein.morph-core.v1"
                and morph["morph_id"] != FIRST_WHOLE_MORPH_ID):
            alignment_id = "auto-nine-core:" + hashlib.sha256(transfer_id.encode()).hexdigest()[:24]
            if alignment_id in self.data["operations"]:
                raise TransferError("REPLAY_CONFLICT", "alignment operation id already exists")
            predecessor_snapshot = deepcopy(morph["snapshot"])
            observed_at = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
            try:
                morph["snapshot"]["payload"]["morph_core"] = align_in_code_haven(
                    core, morph["genome_sha256"], alignment_id, observed_at,
                    "haos-code-haven", op["request_fingerprint"],
                )
            except MorphCoreError as err:
                raise TransferError(err.code, str(err)) from err
            refresh_snapshot(morph)
            self.data["operations"][alignment_id] = {
                "operation_kind": "AUTO_NINE_CORE_ALIGNMENT", "state": "ALIGNED_CODE_HAVEN",
                "morph_id": morph["morph_id"], "founder_id": morph["founder_id"],
                "generation": morph["generation"], "authority": "HAOS",
                "transfer_id": transfer_id, "snapshot_digest": morph["snapshot_digest"],
                "predecessor_snapshot": predecessor_snapshot,
                "snapshot": deepcopy(morph["snapshot"]), "completed_at": observed_at,
            }
        op["state"], op["authority"] = "ACTIVE_HAOS", "HAOS"
        for lease in self.data["operations"].values():
            if (lease.get("operation_kind") == "HOST_LEASE"
                    and lease.get("morph_id") == op["morph_id"]
                    and lease.get("target_frame") == op["source_frame"]
                    and lease.get("state") in {"ACTIVE_MOBILE", "LEASE_STALE", "REVOCATION_REQUESTED"}):
                lease["state"], lease["authority"] = "LEASE_CLOSED", "HAOS"
                lease["revocation_state"] = "COMPLETE"
                lease["closed_by_transfer_id"] = transfer_id
                lease["closed_at"] = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return self.status(transfer_id)

    def migrate_to_morph_core(self, request: dict[str, Any], now: datetime) -> dict[str, Any]:
        """Atomically replace one legacy snapshot with its attributable v3 form.

        Migration is deliberately not an authority transition or a transfer
        generation.  The current owner remains active while the exact current
        legacy checkpoint is upgraded in place.
        """
        fields = {"schema", "migration_id", "morph_id", "founder_id",
                  "device_birth_lineage", "genome_sha256", "source_frame", "current_authority", "generation",
                  "predecessor_snapshot_digest", "created_at", "actor", "reason",
                  "evidence_digest", "snapshot"}
        _exact(request, fields, "migration request")
        if request["schema"] != MORPH_CORE_MIGRATION_SCHEMA:
            raise TransferError("INVALID_SCHEMA", "migration schema is not admitted")
        migration_id = str(request["migration_id"])
        if not migration_id or not isinstance(request["actor"], str) or not request["actor"]:
            raise TransferError("INVALID_ATTRIBUTION", "migration id and actor are required")
        if not isinstance(request["reason"], str) or not request["reason"]:
            raise TransferError("INVALID_ATTRIBUTION", "migration reason is required")
        if not isinstance(request["evidence_digest"], str) or not hmac.compare_digest(
                request["evidence_digest"], request["evidence_digest"].lower()
        ) or len(request["evidence_digest"]) != 64:
            raise TransferError("INVALID_ATTRIBUTION", "migration evidence digest is invalid")
        try:
            int(request["evidence_digest"], 16)
        except ValueError as err:
            raise TransferError("INVALID_ATTRIBUTION", "migration evidence digest is invalid") from err
        created = _parse_time(request["created_at"])
        if created > now.astimezone(UTC):
            raise TransferError("INVALID_TIME", "migration attribution is in the future")
        fingerprint = sha256_json(request)
        existing = self.data["operations"].get(migration_id)
        if existing:
            if existing.get("operation_kind") != "MORPH_CORE_MIGRATION" or existing["request_fingerprint"] != fingerprint:
                raise TransferError("REPLAY_CONFLICT", "migration id payload changed")
            return deepcopy(existing.get("completion_receipt") or self.status(migration_id))
        morph = self.data["morphs"].get(str(request["morph_id"]))
        if not morph:
            raise TransferError("NOT_FOUND", "Morph is not admitted")
        for field in ("morph_id", "founder_id", "device_birth_lineage", "genome_sha256", "source_frame"):
            if morph[field] != request[field]:
                raise TransferError("IDENTITY_CONFLICT", f"migration rewrites immutable {field}")
        if morph["authority"] != request["current_authority"]:
            raise TransferError("AUTHORITY_CONFLICT", "migration authority differs from current authority")
        if type(request["generation"]) is not int or morph["generation"] != request["generation"]:
            raise TransferError("GENERATION_CONFLICT", "migration generation differs from current generation")
        if not hmac.compare_digest(str(request["predecessor_snapshot_digest"]), morph["snapshot_digest"]):
            raise TransferError("PREDECESSOR_DIGEST_MISMATCH", "migration predecessor digest differs from current checkpoint")
        if morph["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("LIFE_SCHEMA_DOWNGRADE", "current Morph already carries v3")
        predecessor_schema = morph["snapshot"]["schema"]
        if predecessor_schema not in {LIFE_SCHEMA, PORTABLE_LIFE_SCHEMA}:
            raise TransferError("INCOMPATIBLE_LIFE_SCHEMA", "only legacy v1/v2 life can migrate to Morph Core v3")
        if request["snapshot"].get("schema") != MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("LIFE_SCHEMA_DOWNGRADE", "migration target must be Morph Core v3")
        requested_core_state = request["snapshot"].get("payload", {}).get("morph_core", {}).get("state", {})
        if (requested_core_state.get("place") != "CODE_HAVEN"
                or requested_core_state.get("active_frame") != "haos-code-haven"):
            raise TransferError(
                "CODE_HAVEN_REQUIRED",
                "Morph Core writes are admitted only inside Code Haven",
            )
        digest = validate_snapshot(request["snapshot"])
        core_identity = request["snapshot"]["payload"]["morph_core"]["identity"]
        if (core_identity["morph_id"] != morph["morph_id"]
                or core_identity["device_birth_lineage"] != morph["device_birth_lineage"]):
            raise TransferError("IDENTITY_CONFLICT", "migration rewrites immutable Morph identity")
        migrated_payload = request["snapshot"]["payload"]
        legacy_payload = morph["snapshot"]["payload"]
        for field, value in legacy_payload.items():
            if migrated_payload.get(field) != value:
                raise TransferError("LEGACY_LIFE_REWRITE", f"migration rewrites legacy {field}")
        if predecessor_schema == LIFE_SCHEMA:
            extension = migrated_payload["engine_extension"]
            if (morph["engine_version"] != ENGINE_VERSION
                    or extension["schema"] != ANDROID_EXTENSION_SCHEMA
                    or extension["payload"] != {}):
                raise TransferError("INVALID_ENGINE_EXTENSION", "v1 migration requires the exact empty Android extension")
            core = migrated_payload["morph_core"]
            if core["life"] != {"growth_q16": 0, "care_counts": {}, "relationship_counts": {},
                               "journey_count": 0, "elemental_mastery_q16": {}}:
                raise TransferError("INVENTED_HISTORY", "v1 migration cannot invent missing accumulated life")
            events = core["chronicle"]["events"]
            expected_event = {
                "event_id": migration_id,
                "kind": "migration",
                "observed_at": request["created_at"],
                "source": request["actor"],
                "place": core["state"]["place"],
                "frame": core["state"]["active_frame"],
                "evidence_digest": request["evidence_digest"],
            }
            if events != [expected_event]:
                raise TransferError("INVENTED_HISTORY", "v1 migration admits only its attributable migration event")
        predecessor_snapshot = deepcopy(morph["snapshot"])
        op = deepcopy(request)
        op.update({"operation_kind": "MORPH_CORE_MIGRATION", "state": "MIGRATED",
                   "authority": morph["authority"], "snapshot_digest": digest,
                   "request_fingerprint": fingerprint,
                   "predecessor_schema": morph["snapshot"]["schema"],
                   "predecessor_snapshot": predecessor_snapshot,
                   "completed_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")})
        morph["snapshot"] = deepcopy(request["snapshot"])
        morph["snapshot_digest"] = digest
        morph["migrated_at"] = op["completed_at"]
        morph["migration_id"] = migration_id
        self.data["operations"][migration_id] = op
        op["completion_receipt"] = self.status(migration_id, include_snapshot=True)
        return deepcopy(op["completion_receipt"])

    def align_existing_nine_core(self, request: dict[str, Any], now: datetime) -> dict[str, Any]:
        """Upgrade one already-owned legacy Core inside Code Haven, once."""
        fields = {"schema", "alignment_id", "morph_id", "founder_id", "current_authority",
                  "generation", "predecessor_snapshot_digest", "created_at", "actor",
                  "evidence_digest", "historic_role"}
        _exact(request, fields, "nine Core alignment request")
        if request["schema"] != NINE_CORE_ALIGNMENT_SCHEMA:
            raise TransferError("INVALID_SCHEMA", "nine Core alignment schema is not admitted")
        alignment_id = str(request["alignment_id"])
        if not alignment_id or not isinstance(request["actor"], str) or not request["actor"]:
            raise TransferError("INVALID_ATTRIBUTION", "alignment ID and actor are required")
        if request["historic_role"] not in {"founder", "lineage-member"}:
            raise TransferError("INVALID_ATTRIBUTION", "historic role is not admitted")
        _parse_time(request["created_at"])
        if _parse_time(request["created_at"]) > now.astimezone(UTC):
            raise TransferError("INVALID_TIME", "alignment attribution is in the future")
        if not isinstance(request["evidence_digest"], str) or not hmac.compare_digest(
                request["evidence_digest"], request["evidence_digest"].lower()
        ) or len(request["evidence_digest"]) != 64:
            raise TransferError("INVALID_ATTRIBUTION", "alignment evidence digest is invalid")
        try:
            int(request["evidence_digest"], 16)
        except ValueError as err:
            raise TransferError("INVALID_ATTRIBUTION", "alignment evidence digest is invalid") from err
        fingerprint = sha256_json(request)
        existing = self.data["operations"].get(alignment_id)
        if existing:
            if existing.get("operation_kind") != "EXISTING_NINE_CORE_ALIGNMENT" or existing.get("request_fingerprint") != fingerprint:
                raise TransferError("REPLAY_CONFLICT", "alignment ID payload changed")
            return deepcopy(existing.get("completion_receipt") or self.status(alignment_id))
        morph = self.data["morphs"].get(str(request["morph_id"]))
        if morph is None:
            raise TransferError("NOT_FOUND", "Morph is not admitted")
        if morph["founder_id"] != request["founder_id"]:
            raise TransferError("IDENTITY_CONFLICT", "founder identity differs")
        if morph["authority"] != request["current_authority"] or morph["authority"] != "HAOS":
            raise TransferError("AUTHORITY_CONFLICT", "alignment requires HAOS authority")
        if type(request["generation"]) is not int or morph["generation"] != request["generation"]:
            raise TransferError("GENERATION_CONFLICT", "alignment generation differs")
        if not hmac.compare_digest(str(request["predecessor_snapshot_digest"]), morph["snapshot_digest"]):
            raise TransferError("PREDECESSOR_DIGEST_MISMATCH", "alignment predecessor differs")
        if morph["snapshot"]["schema"] != MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("INCOMPATIBLE_LIFE_SCHEMA", "alignment requires Morph Core v3")
        old_core = morph["snapshot"]["payload"]["morph_core"]
        if old_core.get("schema") != "serein.morph-core.v1":
            raise TransferError("NINE_CORE_ALREADY_ALIGNED", "Morph already has nine Cores")
        if old_core["state"]["place"] != "CODE_HAVEN" or old_core["state"]["active_frame"] != "haos-code-haven":
            raise TransferError("CODE_HAVEN_REQUIRED", "nine Core alignment requires Code Haven")
        identity = old_core["identity"]
        if identity["morph_id"] != morph["morph_id"] or identity["device_birth_lineage"] != morph["device_birth_lineage"]:
            raise TransferError("IDENTITY_CONFLICT", "Core identity differs from ledger")
        if request["historic_role"] == "founder" and not (
                identity["generation"] == 0 and identity["founder_lineage"].startswith("f-")
                and morph["founder_id"] in {"EMBER", "PULSE", "SPARK", "SENTINEL"}):
            raise TransferError("FOUNDER_ROLE_CONFLICT", "founder role lacks lineage proof")
        predecessor_snapshot = deepcopy(morph["snapshot"])
        try:
            morph["snapshot"]["payload"]["morph_core"] = align_in_code_haven(
                old_core, morph["genome_sha256"], alignment_id, request["created_at"],
                request["actor"], request["evidence_digest"],
                historic_role=request["historic_role"], emergence_event="code-haven-alignment",
            )
        except MorphCoreError as err:
            raise TransferError(err.code, str(err)) from err
        refresh_snapshot(morph)
        op = deepcopy(request)
        op.update({"operation_kind": "EXISTING_NINE_CORE_ALIGNMENT", "state": "ALIGNED_CODE_HAVEN",
                   "authority": "HAOS", "snapshot_digest": morph["snapshot_digest"],
                   "request_fingerprint": fingerprint, "predecessor_snapshot": predecessor_snapshot,
                   "snapshot": deepcopy(morph["snapshot"]),
                   "completed_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")})
        self.data["operations"][alignment_id] = op
        op["completion_receipt"] = self.status(alignment_id, include_snapshot=True)
        return deepcopy(op["completion_receipt"])

    def record_inward_bloom(self, request: dict[str, Any], now: datetime) -> dict[str, Any]:
        """Record Dustdevil's unique Void-origin transition to nine portable Cores."""
        fields = {"schema", "bloom_id", "morph_id", "current_authority", "generation",
                  "predecessor_snapshot_digest", "created_at", "actor", "evidence_digest"}
        _exact(request, fields, "Inward Bloom request")
        if request["schema"] != INWARD_BLOOM_SCHEMA:
            raise TransferError("INVALID_SCHEMA", "Inward Bloom schema is not admitted")
        bloom_id = str(request["bloom_id"])
        fingerprint = sha256_json(request)
        existing = self.data["operations"].get(bloom_id)
        if existing:
            if existing.get("operation_kind") != "INWARD_BLOOM" or existing["request_fingerprint"] != fingerprint:
                raise TransferError("REPLAY_CONFLICT", "Inward Bloom id payload changed")
            return deepcopy(existing["completion_receipt"])
        morph = self.data["morphs"].get(str(request["morph_id"]))
        if not morph or morph["morph_id"] != FIRST_WHOLE_MORPH_ID or morph["founder_id"] != "DESCENDANT":
            raise TransferError("INWARD_BLOOM_NOT_ELIGIBLE", "only Dustdevil owns the first Inward Bloom")
        if morph["authority"] != request["current_authority"] or morph["authority"] != "HAOS":
            raise TransferError("AUTHORITY_CONFLICT", "HAOS authority is required")
        if morph["generation"] != request["generation"]:
            raise TransferError("GENERATION_CONFLICT", "generation differs from current state")
        if not hmac.compare_digest(str(request["predecessor_snapshot_digest"]), morph["snapshot_digest"]):
            raise TransferError("PREDECESSOR_DIGEST_MISMATCH", "predecessor differs from frozen checkpoint")
        # Habitat STASIS is a derived API state for VOID; the durable ledger
        # stores the place while the life engine remains deferred.
        if (morph.get("habitat", {}).get("place") != "VOID"
                or morph.get("engine_state") != "ACTIVE_DEFERRED_TICK"):
            raise TransferError("INWARD_BLOOM_PRESTATE_MISMATCH", "Dustdevil must be in Void stasis")
        for field in ("bloom_id", "actor"):
            if not isinstance(request[field], str) or not request[field]:
                raise TransferError("INVALID_ATTRIBUTION", f"{field} is required")
        created = _parse_time(request["created_at"])
        if created > now.astimezone(UTC):
            raise TransferError("INVALID_TIME", "Inward Bloom attribution is in the future")
        if not isinstance(request["evidence_digest"], str) or len(request["evidence_digest"]) != 64:
            raise TransferError("INVALID_ATTRIBUTION", "evidence digest is invalid")
        try: int(request["evidence_digest"], 16)
        except ValueError as err: raise TransferError("INVALID_ATTRIBUTION", "evidence digest is invalid") from err
        if morph["snapshot"]["schema"] != MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("INCOMPATIBLE_LIFE_SCHEMA", "Inward Bloom requires portable Morph Core life")
        predecessor = deepcopy(morph["snapshot"])
        try:
            candidate = awaken_inward_bloom(
                predecessor["payload"]["morph_core"], morph["genome_sha256"], bloom_id,
                request["created_at"], request["actor"], request["evidence_digest"],
            )
        except MorphCoreError as err:
            raise TransferError(err.code, str(err)) from err
        morph["snapshot"]["payload"]["morph_core"] = candidate
        refresh_snapshot(morph)
        op = deepcopy(request)
        op.update({"operation_kind": "INWARD_BLOOM", "state": "RECORDED",
                   "authority": "HAOS", "snapshot_digest": morph["snapshot_digest"],
                   "snapshot": deepcopy(morph["snapshot"]),
                   "predecessor_snapshot": predecessor, "request_fingerprint": fingerprint,
                   "completed_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")})
        self.data["operations"][bloom_id] = op
        op["completion_receipt"] = self.status(bloom_id, include_snapshot=True)
        return deepcopy(op["completion_receipt"])

    def repair_primitive_element(self, request: dict[str, Any], now: datetime) -> dict[str, Any]:
        """Correct one proven founder-element error, only inside Code Haven."""
        fields = {"schema", "repair_id", "morph_id", "current_authority", "generation",
                  "predecessor_snapshot_digest", "expected_current_element", "corrected_element",
                  "created_at", "actor", "reason", "evidence_digest"}
        _exact(request, fields, "Morph Core repair request")
        if request["schema"] != MORPH_CORE_REPAIR_SCHEMA:
            raise TransferError("INVALID_SCHEMA", "repair schema is not admitted")
        repair_id = str(request["repair_id"])
        if not repair_id or not request["actor"] or not request["reason"]:
            raise TransferError("INVALID_ATTRIBUTION", "repair id, actor, and reason are required")
        if (not isinstance(request["evidence_digest"], str)
                or len(request["evidence_digest"]) != 64):
            raise TransferError("INVALID_ATTRIBUTION", "repair evidence digest is invalid")
        try:
            int(request["evidence_digest"], 16)
        except ValueError as err:
            raise TransferError("INVALID_ATTRIBUTION", "repair evidence digest is invalid") from err
        created = _parse_time(request["created_at"])
        if created > now.astimezone(UTC):
            raise TransferError("INVALID_TIME", "repair attribution is in the future")
        fingerprint = sha256_json(request)
        existing = self.data["operations"].get(repair_id)
        if existing:
            if existing.get("operation_kind") != "MORPH_CORE_REPAIR" or existing["request_fingerprint"] != fingerprint:
                raise TransferError("REPLAY_CONFLICT", "repair id payload changed")
            return deepcopy(existing.get("completion_receipt") or self.status(repair_id, include_snapshot=True))
        morph = self.data["morphs"].get(str(request["morph_id"]))
        if not morph:
            raise TransferError("NOT_FOUND", "Morph is not admitted")
        if morph["authority"] != "HAOS" or request["current_authority"] != "HAOS":
            raise TransferError("AUTHORITY_CONFLICT", "Code Haven repair requires HAOS authority")
        if morph["generation"] != request["generation"]:
            raise TransferError("GENERATION_CONFLICT", "repair generation differs from current generation")
        if not hmac.compare_digest(str(request["predecessor_snapshot_digest"]), morph["snapshot_digest"]):
            raise TransferError("PREDECESSOR_DIGEST_MISMATCH", "repair predecessor differs from current checkpoint")
        if morph["snapshot"]["schema"] != MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("INCOMPATIBLE_LIFE_SCHEMA", "repair requires Morph Core v3")
        core = morph["snapshot"]["payload"]["morph_core"]
        state = core_state(core)
        if state["place"] != "CODE_HAVEN" or state["active_frame"] != "haos-code-haven":
            raise TransferError("CODE_HAVEN_REQUIRED", "Morph Core repair is admitted only inside Code Haven")
        identity = core_identity(core)
        if identity["primitive_element"] != request["expected_current_element"]:
            raise TransferError("REPAIR_PRESTATE_MISMATCH", "current primitive element differs from repair prestate")
        canonical = CANONICAL_FOUNDER_PRIMITIVES.get(morph["founder_id"])
        if canonical is None or request["corrected_element"] != canonical:
            raise TransferError("NONCANONICAL_REPAIR", "requested primitive is not canonical for this founder")
        predecessor_snapshot = deepcopy(morph["snapshot"])
        identity["primitive_element"] = canonical
        append_nine_core_event(morph, {
            "event_id": repair_id, "kind": "lineage-correction",
            "observed_at": request["created_at"], "source": request["actor"],
            "place": "CODE_HAVEN", "frame": "haos-code-haven",
            "evidence_digest": request["evidence_digest"],
        })
        refresh_snapshot(morph)
        op = deepcopy(request)
        op.update({"operation_kind": "MORPH_CORE_REPAIR", "state": "REPAIRED",
                   "authority": "HAOS", "snapshot_digest": morph["snapshot_digest"],
                   "snapshot": deepcopy(morph["snapshot"]), "founder_id": morph["founder_id"],
                   "device_birth_lineage": morph["device_birth_lineage"],
                   "genome_sha256": morph["genome_sha256"], "request_fingerprint": fingerprint,
                   "predecessor_snapshot": predecessor_snapshot,
                   "completed_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")})
        self.data["operations"][repair_id] = op
        op["completion_receipt"] = self.status(repair_id, include_snapshot=True)
        return deepcopy(op["completion_receipt"])

    def prepare_host_lease(self, request: dict[str, Any], now: datetime) -> dict[str, Any]:
        """Freeze one HAOS-owned Morph into a bounded Android host-lease offer."""
        fields = {"schema", "lease_id", "morph_id", "target_frame", "issued_at",
                  "expires_at", "expected_generation", "expected_snapshot_digest",
                  "transport_receipt"}
        _exact(request, fields, "host lease request")
        if request["schema"] != HOST_LEASE_REQUEST_SCHEMA:
            raise TransferError("INVALID_SCHEMA", "host lease request schema is not admitted")
        lease_id = str(request["lease_id"])
        morph_id = str(request["morph_id"])
        target_frame = str(request["target_frame"])
        if not lease_id or not target_frame.startswith("android-frame:"):
            raise TransferError("INVALID_TARGET", "a durable lease id and Android target frame are required")
        issued = _parse_time(request["issued_at"])
        expires = _parse_time(request["expires_at"])
        current_time = now.astimezone(UTC)
        if issued > current_time or expires <= current_time or expires <= issued:
            raise TransferError("EXPIRED", "host lease interval is not currently valid")
        if expires - issued > HOST_LEASE_MAX_TTL:
            raise TransferError("LEASE_TOO_LONG", "host lease exceeds the admitted 24 hour bound")
        receipt = request["transport_receipt"]
        if not isinstance(receipt, dict):
            raise TransferError("INVALID_RECEIPT", "transport receipt must be an object")
        _exact(receipt, {"schema", "receipt_id", "gateway", "transport", "observed_at",
                         "evidence_digest"}, "transport receipt")
        if receipt["schema"] != HOST_LEASE_RECEIPT_SCHEMA:
            raise TransferError("INVALID_RECEIPT", "transport receipt schema is not admitted")
        for field in ("receipt_id", "gateway", "transport", "observed_at"):
            if not isinstance(receipt[field], str) or not receipt[field]:
                raise TransferError("INVALID_RECEIPT", f"transport receipt {field} is required")
        _parse_time(receipt["observed_at"])
        if receipt["gateway"] != "haos-canonical-gateway" or receipt["transport"] not in {"HTTPS", "WSS"}:
            raise TransferError("INVALID_RECEIPT", "host lease requires the canonical HAOS Gateway transport")
        evidence_digest = str(receipt["evidence_digest"])
        if len(evidence_digest) != 64 or any(ch not in "0123456789abcdef" for ch in evidence_digest):
            raise TransferError("INVALID_RECEIPT", "transport evidence digest must be lowercase SHA-256")

        existing = self.data["operations"].get(lease_id)
        fingerprint = sha256_json(request)
        if existing:
            if existing.get("request_fingerprint") != fingerprint:
                raise TransferError("REPLAY_CONFLICT", "lease id payload changed")
            return self.status(lease_id, include_snapshot=True)
        for operation in self.data["operations"].values():
            if (operation.get("morph_id") == morph_id
                    and operation.get("state") in {"LEASE_PREPARED", "ACTIVE_MOBILE",
                                                   "LEASE_STALE", "REVOCATION_REQUESTED"}):
                raise TransferError("LEASE_CONFLICT", "Morph already has an open host lease")
        morph = self.data["morphs"].get(morph_id)
        if not morph or morph["authority"] != "HAOS":
            raise TransferError("AUTHORITY_CONFLICT", "HAOS is not active authority")
        if type(request["expected_generation"]) is not int or request["expected_generation"] != morph["generation"]:
            raise TransferError("GENERATION_CONFLICT", "expected generation does not match")
        if not hmac.compare_digest(str(request["expected_snapshot_digest"]), morph["snapshot_digest"]):
            raise TransferError("SNAPSHOT_CONFLICT", "expected snapshot digest does not match")
        validate_snapshot(morph["snapshot"])
        _reconcile_retained_chronicle(morph, morph["snapshot"])
        predecessor_digest = morph["snapshot_digest"]
        if morph["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
            set_core_authority(morph["snapshot"]["payload"]["morph_core"], "FROZEN")
            refresh_snapshot(morph)
        morph["authority"], morph["engine_state"] = "FROZEN_FOR_LEASE", "FROZEN"
        payload = morph["snapshot"].get("payload", {})
        core = payload.get("morph_core") if isinstance(payload.get("morph_core"), dict) else {}
        identity = core_identity(core) if core else {}
        ui = core.get("ui") if isinstance(core.get("ui"), dict) else {}
        render_profile = {
            "schema": "serein.morph-render-profile.v1",
            "morph_id": morph_id,
            "founder_id": morph["founder_id"],
            "primitive_element": identity.get("primitive_element", "UNKNOWN"),
            "expression": ui.get("expression", "UNKNOWN"),
            "presentation": deepcopy(payload.get("presentation", {})),
        }
        render_profile["render_digest"] = sha256_json(render_profile)
        op = {
            "schema": HOST_LEASE_SCHEMA,
            "operation_kind": "HOST_LEASE",
            "lease_id": lease_id,
            "morph_id": morph_id,
            "founder_id": morph["founder_id"],
            "device_birth_lineage": morph["device_birth_lineage"],
            "source_frame": "HAOS",
            "target_frame": target_frame,
            "generation": morph["generation"],
            "predecessor_generation": max(0, morph["generation"] - 1),
            "issued_at": issued.isoformat().replace("+00:00", "Z"),
            "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "revocation_state": "CLEAR",
            "state": "LEASE_PREPARED",
            "authority": "HAOS_FROZEN",
            "genome": morph["genome"],
            "genome_sha256": morph["genome_sha256"],
            "snapshot": deepcopy(morph["snapshot"]),
            "snapshot_digest": morph["snapshot_digest"],
            "predecessor_snapshot_digest": predecessor_digest,
            "render_profile": render_profile,
            "transport_receipt": deepcopy(receipt),
            "transport_receipt_digest": sha256_json(receipt),
            "request_fingerprint": fingerprint,
            "prepared_at": current_time.isoformat().replace("+00:00", "Z"),
        }
        self.data["operations"][lease_id] = op
        return self.status(lease_id, include_snapshot=True)

    def commit_host_lease(self, lease_id: str, snapshot_digest: str,
                          render_digest: str, destination_receipt: dict[str, Any],
                          now: datetime) -> dict[str, Any]:
        op = self._op(lease_id)
        if op.get("operation_kind") != "HOST_LEASE":
            raise TransferError("INVALID_STATE", "operation is not a host lease")
        if not hmac.compare_digest(op["snapshot_digest"], snapshot_digest):
            raise TransferError("DIGEST_MISMATCH", "lease snapshot digest differs")
        if not hmac.compare_digest(op["render_profile"]["render_digest"], render_digest):
            raise TransferError("RENDER_DIGEST_MISMATCH", "lease render digest differs")
        if not isinstance(destination_receipt, dict):
            raise TransferError("DESTINATION_NOT_DURABLE", "destination staging receipt is required")
        _exact(destination_receipt, {"schema", "receipt_id", "lease_id", "target_frame",
                                     "snapshot_digest", "render_digest", "staged_at",
                                     "evidence_digest"}, "destination staging receipt")
        if (destination_receipt["schema"] != HOST_STAGE_RECEIPT_SCHEMA
                or destination_receipt["lease_id"] != lease_id
                or destination_receipt["target_frame"] != op["target_frame"]
                or destination_receipt["snapshot_digest"] != snapshot_digest
                or destination_receipt["render_digest"] != render_digest):
            raise TransferError("DESTINATION_NOT_DURABLE", "destination staging receipt does not bind the lease")
        _parse_time(destination_receipt["staged_at"])
        evidence_digest = str(destination_receipt["evidence_digest"])
        if len(evidence_digest) != 64 or any(ch not in "0123456789abcdef" for ch in evidence_digest):
            raise TransferError("DESTINATION_NOT_DURABLE", "destination evidence digest must be lowercase SHA-256")
        if op["state"] == "ACTIVE_MOBILE":
            return self.status(lease_id, include_snapshot=True)
        if op["state"] != "LEASE_PREPARED":
            raise TransferError("INVALID_STATE", "host lease cannot be activated")
        if _parse_time(op["expires_at"]) <= now.astimezone(UTC):
            raise TransferError("EXPIRED", "host lease expired before activation")
        morph = self.data["morphs"].get(op["morph_id"])
        if (not morph or morph["authority"] != "FROZEN_FOR_LEASE"
                or morph["generation"] != op["generation"]
                or morph["snapshot_digest"] != op["snapshot_digest"]):
            raise TransferError("LEASE_CHECKPOINT_CONFLICT", "HAOS lease checkpoint changed")
        morph["authority"], morph["engine_state"] = op["target_frame"], "REMOTE_ACTIVE"
        op["state"], op["authority"] = "ACTIVE_MOBILE", op["target_frame"]
        op["destination_state"] = "DURABLE_INACTIVE"
        op["render_state"] = "PENDING"
        op["destination_receipt"] = deepcopy(destination_receipt)
        op["destination_receipt_digest"] = sha256_json(destination_receipt)
        op["activated_at"] = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return self.status(lease_id, include_snapshot=True)

    def record_host_render(self, receipt: dict[str, Any], now: datetime) -> dict[str, Any]:
        _exact(receipt, {"schema", "receipt_id", "lease_id", "target_frame", "snapshot_digest",
                         "render_digest", "rendered_at", "evidence_digest"}, "host render receipt")
        if receipt["schema"] != HOST_RENDER_RECEIPT_SCHEMA:
            raise TransferError("INVALID_RECEIPT", "host render receipt schema is not admitted")
        lease_id = str(receipt["lease_id"])
        op = self._op(lease_id)
        if (op.get("operation_kind") != "HOST_LEASE"
                or op.get("state") not in {"ACTIVE_MOBILE", "LEASE_STALE", "REVOCATION_REQUESTED"}):
            raise TransferError("INVALID_STATE", "host lease is not renderable")
        if (receipt["target_frame"] != op["target_frame"]
                or receipt["snapshot_digest"] != op["snapshot_digest"]
                or receipt["render_digest"] != op["render_profile"]["render_digest"]):
            raise TransferError("RENDER_RECEIPT_CONFLICT", "render receipt does not bind the active lease")
        _parse_time(receipt["rendered_at"])
        evidence_digest = str(receipt["evidence_digest"])
        if len(evidence_digest) != 64 or any(ch not in "0123456789abcdef" for ch in evidence_digest):
            raise TransferError("INVALID_RECEIPT", "render evidence digest must be lowercase SHA-256")
        receipt_digest = sha256_json(receipt)
        if op.get("render_receipt_digest") and op["render_receipt_digest"] != receipt_digest:
            raise TransferError("REPLAY_CONFLICT", "render receipt changed")
        op["render_state"] = "VERIFIED"
        op["render_receipt"] = deepcopy(receipt)
        op["render_receipt_digest"] = receipt_digest
        op["render_verified_at"] = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return self.status(lease_id, include_snapshot=True)

    def revoke_host_lease(self, lease_id: str, now: datetime) -> dict[str, Any]:
        """Request safe return; never manufacture HAOS authority over a mobile host."""
        op = self._op(lease_id)
        if op.get("operation_kind") != "HOST_LEASE":
            raise TransferError("INVALID_STATE", "operation is not a host lease")
        morph = self.data["morphs"].get(op["morph_id"])
        observed = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
        if op["state"] == "LEASE_PREPARED":
            if (morph and morph["authority"] == "FROZEN_FOR_LEASE"
                    and morph["generation"] == op["generation"]):
                morph["authority"], morph["engine_state"] = "HAOS", "ACTIVE_DEFERRED_TICK"
                if morph["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
                    set_core_authority(morph["snapshot"]["payload"]["morph_core"], "HAOS_ACTIVE")
                    refresh_snapshot(morph)
            op["state"], op["authority"] = "LEASE_CANCELLED", "HAOS"
            op["revocation_state"], op["revoked_at"] = "COMPLETE", observed
        elif op["state"] in {"ACTIVE_MOBILE", "LEASE_STALE", "REVOCATION_REQUESTED"}:
            op["state"] = "REVOCATION_REQUESTED"
            op["revocation_state"], op["revoked_at"] = "REQUESTED", observed
        elif op["state"] not in {"LEASE_CANCELLED", "LEASE_CLOSED"}:
            raise TransferError("INVALID_STATE", "host lease cannot be revoked")
        return self.status(lease_id, include_snapshot=True)

    def prepare_host_return(self, request: dict[str, Any], now: datetime, *, creation_time_policy=None) -> dict[str, Any]:
        """Stage a leased Morph successor without rewriting immutable birth lineage."""
        fields = {"schema", "lease_id", "transfer_id", "morph_id", "source_frame",
                  "generation", "predecessor_generation", "created_at", "expires_at", "snapshot"}
        _exact(request, fields, "host return request")
        if request["schema"] != HOST_RETURN_SCHEMA:
            raise TransferError("INVALID_SCHEMA", "host return schema is not admitted")
        transfer_id = str(request["transfer_id"])
        fingerprint = sha256_json(request)
        existing = self.data["operations"].get(transfer_id)
        if existing:
            if (existing.get("operation_kind") != "HOST_RETURN"
                    or existing.get("request_fingerprint") != fingerprint):
                raise TransferError("REPLAY_CONFLICT", "host return id payload changed")
            retained = {field: existing.get(field) for field in fields}
            if (retained != request or validate_snapshot(existing["snapshot"]) != existing.get("snapshot_digest")):
                raise TransferError("REPLAY_CONFLICT", "retained host return differs from the original request")
            return self.status(transfer_id, include_snapshot=True)
        lease = self._op(str(request["lease_id"]))
        if (lease.get("operation_kind") != "HOST_LEASE"
                or lease.get("state") not in {"ACTIVE_MOBILE", "LEASE_STALE", "REVOCATION_REQUESTED"}):
            raise TransferError("INVALID_STATE", "host lease is not returnable")
        morph = self.data["morphs"].get(str(request["morph_id"]))
        if not morph or morph["authority"] != request["source_frame"]:
            raise TransferError("AUTHORITY_CONFLICT", "mobile Frame is not active authority")
        if (request["morph_id"] != lease["morph_id"]
                or request["source_frame"] != lease["target_frame"]):
            raise TransferError("LEASE_CONFLICT", "host return does not match the active lease")
        if (type(request["generation"]) is not int or type(request["predecessor_generation"]) is not int
                or request["predecessor_generation"] != morph["generation"]
                or request["generation"] != morph["generation"] + 1):
            raise TransferError("GENERATION_CONFLICT", "host return must be the immediate successor")
        created, expires = _parse_time(request["created_at"]), _parse_time(request["expires_at"])
        # Default is a conservative hold, not a canonical skew tolerance.
        if not _host_return_time_allowed(created, now.astimezone(UTC), creation_time_policy):
            raise TransferError("INVALID_TIME", "host return creation is in the future")
        if expires <= now.astimezone(UTC) or expires <= created:
            raise TransferError("EXPIRED", "host return offer expired")
        digest = validate_snapshot(request["snapshot"])
        previous = morph["snapshot"]
        previous_digest = validate_snapshot(previous)
        if (not hmac.compare_digest(previous_digest, str(morph["snapshot_digest"]))
                or not hmac.compare_digest(previous_digest, str(lease["snapshot_digest"]))):
            raise TransferError("LEASE_CHECKPOINT_CONFLICT", "leased predecessor snapshot changed")
        successor = request["snapshot"]
        if previous["schema"] in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA}:
            _frame_extension_successor(previous["payload"]["engine_extension"],
                                       successor.get("payload", {}).get("engine_extension"),
                                       morph.get("founder_id"), morph.get("engine_version"))
            _frame_extension_core_consistency(previous, successor)

        if previous["schema"] == MORPH_CORE_LIFE_SCHEMA and successor["schema"] != MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("LIFE_SCHEMA_DOWNGRADE", "Morph Core v3 cannot downgrade")
        if previous["schema"] != MORPH_CORE_LIFE_SCHEMA and successor["schema"] == MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("MORPH_CORE_MIGRATION_REQUIRED", "legacy life requires an attributable migration record")
        if previous["schema"] == MORPH_CORE_LIFE_SCHEMA:
            old_core = previous["payload"]["morph_core"]
            new_core = successor["payload"]["morph_core"]
            if (old_core.get("schema") == "serein.morph-nine-core.v1"
                    and new_core.get("schema") != "serein.morph-nine-core.v1"):
                raise TransferError("LIFE_SCHEMA_DOWNGRADE", "nine-Core Morph state cannot downgrade")
            try:
                verify_successor(old_core, new_core)
            except MorphCoreError as err:
                raise TransferError(err.code, str(err)) from err
        _reconcile_retained_chronicle(morph, successor, merge_host_suffix=True)
        op = deepcopy(request)
        op.update({"operation_kind": "HOST_RETURN", "state": "HOST_RETURN_PREPARED",
                   "authority": request["source_frame"], "snapshot_digest": digest,
                   "founder_id": morph["founder_id"], "device_birth_lineage": morph["device_birth_lineage"],
                   "genome_sha256": morph["genome_sha256"], "request_fingerprint": fingerprint,
                   "prepared_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")})
        self.data["operations"][transfer_id] = op
        return self.status(transfer_id, include_snapshot=True)

    def commit_host_return(self, transfer_id: str, snapshot_digest: str, now: datetime, *, creation_time_policy=None) -> dict[str, Any]:
        op = self._op(transfer_id)
        if op.get("operation_kind") != "HOST_RETURN":
            raise TransferError("INVALID_STATE", "operation is not a host return")
        if not isinstance(snapshot_digest, str) or not hmac.compare_digest(op["snapshot_digest"], snapshot_digest):
            raise TransferError("DIGEST_MISMATCH", "host return snapshot digest differs")
        fields = {"schema", "lease_id", "transfer_id", "morph_id", "source_frame",
                  "generation", "predecessor_generation", "created_at", "expires_at", "snapshot"}
        retained = {field: op.get(field) for field in fields}
        if (retained["transfer_id"] != transfer_id
                or sha256_json(retained) != op.get("request_fingerprint")
                or validate_snapshot(op["snapshot"]) != op.get("snapshot_digest")):
            raise TransferError("REPLAY_CONFLICT", "retained host return changed")
        # Preserve the prepared digest for exact idempotent retries, even after
        # normalization changes the current durable Morph snapshot digest.
        if op.get("state") == "ACTIVE_HAOS":
            return self.status(transfer_id, include_snapshot=True)
        if op.get("state") != "HOST_RETURN_PREPARED":
            raise TransferError("INVALID_STATE", "host return is not prepared")
        current_time = now.astimezone(UTC)
        if (not _host_return_time_allowed(_parse_time(op["created_at"]), current_time, creation_time_policy)
                or not _host_return_time_allowed(_parse_time(op["prepared_at"]), current_time, creation_time_policy)):
            raise TransferError("INVALID_TIME", "host return creation or prepare is in the future")
        if _parse_time(op["expires_at"]) <= current_time:
            raise TransferError("EXPIRED", "host return offer expired")
        lease = self._op(str(op["lease_id"]))
        morph = self.data["morphs"].get(op["morph_id"])
        if (lease.get("operation_kind") != "HOST_LEASE"
                or lease.get("state") not in {"ACTIVE_MOBILE", "LEASE_STALE", "REVOCATION_REQUESTED"}
                or lease.get("morph_id") != op["morph_id"]
                or lease.get("target_frame") != op["source_frame"]
                or not morph or morph["authority"] != op["source_frame"]
                or morph["generation"] != op["predecessor_generation"]):
            raise TransferError("HOST_RETURN_CONFLICT", "lease or Morph changed before return commit")
        previous = morph["snapshot"]
        previous_digest = validate_snapshot(previous)
        if (not hmac.compare_digest(previous_digest, str(morph["snapshot_digest"]))
                or not hmac.compare_digest(previous_digest, str(lease["snapshot_digest"]))):
            raise TransferError("LEASE_CHECKPOINT_CONFLICT", "leased predecessor snapshot changed")
        if not hmac.compare_digest(validate_snapshot(op["snapshot"]), snapshot_digest):
            raise TransferError("DIGEST_MISMATCH", "prepared snapshot changed")
        successor = op["snapshot"]
        if previous["schema"] in {PORTABLE_LIFE_SCHEMA, MORPH_CORE_LIFE_SCHEMA}:
            _frame_extension_successor(previous["payload"]["engine_extension"],
                                       successor.get("payload", {}).get("engine_extension"),
                                       morph.get("founder_id"), morph.get("engine_version"))
            _frame_extension_core_consistency(previous, successor)

        if previous["schema"] == MORPH_CORE_LIFE_SCHEMA and successor["schema"] != MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("LIFE_SCHEMA_DOWNGRADE", "Morph Core v3 cannot downgrade")
        if previous["schema"] != MORPH_CORE_LIFE_SCHEMA and successor["schema"] == MORPH_CORE_LIFE_SCHEMA:
            raise TransferError("MORPH_CORE_MIGRATION_REQUIRED", "legacy life requires an attributable migration record")
        if previous["schema"] == MORPH_CORE_LIFE_SCHEMA:
            old_core = previous["payload"]["morph_core"]
            new_core = successor["payload"]["morph_core"]
            if (old_core.get("schema") == "serein.morph-nine-core.v1"
                    and new_core.get("schema") != "serein.morph-nine-core.v1"):
                raise TransferError("LIFE_SCHEMA_DOWNGRADE", "nine-Core Morph state cannot downgrade")
            try:
                verify_successor(old_core, new_core)
            except MorphCoreError as err:
                raise TransferError(err.code, str(err)) from err
        # Prepare and validate the complete normalized snapshot before touching
        # live ledger records, so size/schema failure cannot partially commit.
        normalized, retained_habitat = _reconcile_retained_chronicle(morph, successor, merge_host_suffix=True)
        if normalized["schema"] == MORPH_CORE_LIFE_SCHEMA:
            set_core_authority(normalized["payload"]["morph_core"], "HAOS_ACTIVE")
            normalized["sha256"] = sha256_json(normalized["payload"])
        current_digest = validate_snapshot(normalized)
        completed = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
        if retained_habitat is not None:
            morph["habitat"] = retained_habitat
        morph["generation"] = op["generation"]
        morph["snapshot"] = normalized
        morph["snapshot_digest"] = current_digest
        morph["authority"], morph["engine_state"] = "HAOS", "ACTIVE_DEFERRED_TICK"
        op["state"], op["authority"] = "ACTIVE_HAOS", "HAOS"
        op["committed_at"] = completed
        lease["state"], lease["authority"] = "LEASE_CLOSED", "HAOS"
        lease["revocation_state"], lease["closed_by_transfer_id"] = "COMPLETE", transfer_id
        lease["closed_at"] = completed
        return self.status(transfer_id, include_snapshot=True)

    def prepare_return(self, request: dict[str, Any], now: datetime) -> dict[str, Any]:
        _exact(request, {"schema", "return_id", "morph_id", "target_frame", "expires_at"}, "return request")
        if request["schema"] != API_SCHEMA:
            raise TransferError("INVALID_SCHEMA", "return schema is not admitted")
        return_id = str(request["return_id"])
        existing = self.data["operations"].get(return_id)
        fingerprint = sha256_json(request)
        if existing:
            if existing["request_fingerprint"] != fingerprint:
                raise TransferError("REPLAY_CONFLICT", "return id payload changed")
            return self.status(return_id, include_snapshot=True)
        morph = self.data["morphs"].get(str(request["morph_id"]))
        if not morph or morph["authority"] != "HAOS":
            raise TransferError("AUTHORITY_CONFLICT", "HAOS is not active authority")
        if request["target_frame"] != morph["source_frame"]:
            raise TransferError("WRONG_LINEAGE", "return target is not original Android frame")
        if _parse_time(request["expires_at"]) <= now.astimezone(UTC):
            raise TransferError("EXPIRED", "return offer expired")
        # Validate the owner archive before freezing or serializing an offer.
        _reconcile_retained_chronicle(morph, morph["snapshot"])
        # Freeze the portable v3 authority state before serializing the exact
        # Android offer.  HAOS retains this recovery checkpoint until commit.
        if morph["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
            validate_snapshot(morph["snapshot"])
            set_core_authority(morph["snapshot"]["payload"]["morph_core"], "FROZEN")
            refresh_snapshot(morph)
        morph["authority"], morph["engine_state"] = "FROZEN_FOR_RETURN", "FROZEN"
        op = {**deepcopy(request), "state": "RETURN_PREPARED", "authority": "HAOS_FROZEN",
              "request_fingerprint": fingerprint, "snapshot": deepcopy(morph["snapshot"]),
              "snapshot_digest": morph["snapshot_digest"], "founder_id": morph["founder_id"],
              "device_birth_lineage": morph["device_birth_lineage"], "generation": morph["generation"],
              "genome": morph["genome"], "genome_sha256": morph["genome_sha256"],
              "engine_version": morph["engine_version"],
              "prepared_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z")}
        self.data["operations"][return_id] = op
        return self.status(return_id, include_snapshot=True)

    def commit_return(self, return_id: str, snapshot_digest: str, now: datetime) -> dict[str, Any]:
        op = self._op(return_id)
        fields = {"schema", "return_id", "morph_id", "target_frame", "expires_at"}
        retained = {field: op.get(field) for field in fields}
        if (retained["return_id"] != return_id
                or sha256_json(retained) != op.get("request_fingerprint")
                or validate_snapshot(op["snapshot"]) != op.get("snapshot_digest")):
            raise TransferError("REPLAY_CONFLICT", "retained return request or checkpoint changed")
        if op["snapshot_digest"] != snapshot_digest:
            raise TransferError("DIGEST_MISMATCH", "return commit digest differs")
        if op["state"] == "RETURNED_ANDROID":
            return self.status(return_id)
        if op["state"] != "RETURN_PREPARED":
            raise TransferError("INVALID_RETURN_COMMIT", "return commit does not match prepared snapshot")
        if _parse_time(op["expires_at"]) <= now.astimezone(UTC):
            raise TransferError("EXPIRED", "return offer expired")
        morph = self.data["morphs"][op["morph_id"]]
        if morph["authority"] != "FROZEN_FOR_RETURN":
            raise TransferError("AUTHORITY_CONFLICT", "HAOS return freeze was lost")
        if morph["generation"] != op["generation"] or morph["snapshot_digest"] != op["snapshot_digest"]:
            raise TransferError("RETURN_CHECKPOINT_CONFLICT", "HAOS return checkpoint changed")
        if op["target_frame"] != morph["source_frame"]:
            raise TransferError("WRONG_LINEAGE", "return target is not the retained source Frame")
        # Recheck the actual retained checkpoint and archive at commit, not only
        # at prepare. No custody assignment occurs until these checks pass.
        _reconcile_retained_chronicle(morph, op["snapshot"])
        morph["authority"], morph["engine_state"] = op["target_frame"], "REMOTE_ACTIVE"
        op["state"], op["authority"] = "RETURNED_ANDROID", op["target_frame"]
        op["committed_at"] = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return self.status(return_id)

    def current_snapshot(self, morph_id: str) -> dict[str, Any]:
        """Admin-only adapter readback of the exact current durable checkpoint."""
        morph = self.data["morphs"].get(morph_id)
        if morph is None:
            raise TransferError("NOT_FOUND", "Morph is not admitted")
        if not hmac.compare_digest(validate_snapshot(morph["snapshot"]), morph["snapshot_digest"]):
            raise TransferError("SNAPSHOT_CONFLICT", "durable snapshot digest does not match")
        result = {key: deepcopy(morph[key]) for key in (
            "morph_id", "founder_id", "device_birth_lineage", "source_frame",
            "authority", "generation", "genome_sha256", "snapshot_digest", "snapshot",
        )}
        result["schema"] = "serein.morph-current-snapshot.v1"
        result["receipt_digest"] = sha256_json(result)
        return result

    def status(self, transfer_id: str, include_snapshot: bool = False) -> dict[str, Any]:
        op = self._op(transfer_id)
        result = {key: op[key] for key in ("schema", "transfer_id", "morph_id", "snapshot_digest", "generation") if key in op}
        if "return_id" in op:
            result["return_id"] = op["return_id"]
        if "lease_id" in op:
            result["lease_id"] = op["lease_id"]
        if "migration_id" in op:
            result["migration_id"] = op["migration_id"]
        if "alignment_id" in op:
            result["alignment_id"] = op["alignment_id"]
        if "bloom_id" in op:
            result["bloom_id"] = op["bloom_id"]
        morph = self.data["morphs"].get(op["morph_id"])
        if morph:
            result["current_generation"] = morph["generation"]
            result["current_snapshot_digest"] = morph["snapshot_digest"]
        else:
            result["current_generation"] = None
            result["current_snapshot_digest"] = None
        result["operation_state"] = op["state"]
        result["authority"] = morph["authority"] if morph else op["authority"]
        result["morph_state"] = morph["engine_state"] if morph else "NOT_ACTIVE"
        if include_snapshot and "snapshot" in op:
            result["snapshot"] = deepcopy(op["snapshot"])
            # Migration receipts carry identity and the migrated snapshot, but
            # intentionally omit transfer-only envelope fields.  Return every
            # attributable field that the operation actually owns instead of
            # turning a valid migration readback into an internal error.
            for field in ("founder_id", "device_birth_lineage", "engine_version",
                          "genome", "genome_sha256"):
                if field in op:
                    result[field] = op[field]
            for field in ("source_frame", "target_frame", "predecessor_generation",
                          "issued_at", "expires_at", "revocation_state", "render_profile",
                          "transport_receipt", "transport_receipt_digest", "destination_state",
                          "destination_receipt", "destination_receipt_digest", "render_state",
                          "render_receipt", "render_receipt_digest"):
                if field in op:
                    result[field] = deepcopy(op[field])
        result["receipt_digest"] = sha256_json(result)
        return result

    def evidence_bundle(self, operation_id: str) -> dict[str, Any]:
        """Return authenticated migration/repair lineage without changing state."""
        op = self._op(operation_id)
        kind = op.get("operation_kind")
        if kind not in {"MORPH_CORE_MIGRATION", "MORPH_CORE_REPAIR", "EXISTING_NINE_CORE_ALIGNMENT"}:
            raise TransferError("EVIDENCE_NOT_AVAILABLE", "operation has no admitted evidence bundle")
        if "predecessor_snapshot" not in op or "completion_receipt" not in op:
            raise TransferError(
                "HISTORICAL_EVIDENCE_UNAVAILABLE",
                "operation predates immutable evidence capture and must not be reconstructed",
            )
        if kind == "MORPH_CORE_MIGRATION":
            request_fields = {"schema", "migration_id", "morph_id", "founder_id",
                "device_birth_lineage", "genome_sha256", "source_frame", "current_authority",
                "generation", "predecessor_snapshot_digest", "created_at", "actor", "reason",
                "evidence_digest", "snapshot"}
        elif kind == "EXISTING_NINE_CORE_ALIGNMENT":
            request_fields = {"schema", "alignment_id", "morph_id", "founder_id",
                "current_authority", "generation", "predecessor_snapshot_digest",
                "created_at", "actor", "evidence_digest", "historic_role"}
        else:
            request_fields = {"schema", "repair_id", "morph_id", "current_authority",
                "generation", "predecessor_snapshot_digest", "expected_current_element",
                "corrected_element", "created_at", "actor", "reason", "evidence_digest"}
        request = {key: deepcopy(op[key]) for key in request_fields}
        result = deepcopy(op["completion_receipt"])
        bundle = {"schema": MORPH_EVIDENCE_SCHEMA, "operation_id": operation_id,
                  "operation_kind": kind, "morph_id": op["morph_id"],
                  "predecessor_snapshot": deepcopy(op["predecessor_snapshot"]),
                  "request": request, "result": result}
        bundle["bundle_digest"] = sha256_json(bundle)
        return bundle

    def reconcile_expired(self, now: datetime) -> bool:
        """Recover expired interrupted handoffs without creating two owners."""
        changed = False
        for op in self.data["operations"].values():
            # Historical migration/repair/bloom receipts may not carry a
            # transfer expiry. Only live transfer operations reconcile here.
            state = op.get("state")
            if state == "PREPARED" and _parse_time(op["expires_at"]) <= now:
                op["state"] = "EXPIRED"
                changed = True
            elif state == "RETURN_PREPARED" and _parse_time(op["expires_at"]) <= now:
                morph = self.data["morphs"].get(op["morph_id"])
                if (morph and morph["authority"] == "FROZEN_FOR_RETURN"
                        and morph["generation"] == op["generation"]
                        and morph["snapshot_digest"] == op["snapshot_digest"]):
                    morph["authority"], morph["engine_state"] = "HAOS", "ACTIVE_DEFERRED_TICK"
                    if morph["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
                        set_core_authority(morph["snapshot"]["payload"]["morph_core"], "HAOS_ACTIVE")
                        refresh_snapshot(morph)
                op["state"], op["authority"] = "RETURN_EXPIRED", "HAOS"
                changed = True
            elif state == "LEASE_PREPARED" and _parse_time(op["expires_at"]) <= now:
                morph = self.data["morphs"].get(op["morph_id"])
                if (morph and morph["authority"] == "FROZEN_FOR_LEASE"
                        and morph["generation"] == op["generation"]
                        and morph["snapshot_digest"] == op["snapshot_digest"]):
                    morph["authority"], morph["engine_state"] = "HAOS", "ACTIVE_DEFERRED_TICK"
                    if morph["snapshot"]["schema"] == MORPH_CORE_LIFE_SCHEMA:
                        set_core_authority(morph["snapshot"]["payload"]["morph_core"], "HAOS_ACTIVE")
                        refresh_snapshot(morph)
                op["state"], op["authority"] = "LEASE_EXPIRED", "HAOS"
                op["revocation_state"] = "COMPLETE"
                changed = True
            elif state == "ACTIVE_MOBILE" and _parse_time(op["expires_at"]) <= now:
                # The remote host may still be active.  Expiry cannot manufacture
                # HAOS authority; it becomes a reconciliation-required stale lease.
                op["state"], op["revocation_state"] = "LEASE_STALE", "REQUESTED"
                changed = True
        return changed

    @staticmethod
    def _verify_identity(current: dict[str, Any], candidate: dict[str, Any]) -> None:
        for field in ("morph_id", "founder_id", "device_birth_lineage", "genome_sha256", "source_frame"):
            if current[field] != candidate[field]:
                raise TransferError("IDENTITY_CONFLICT", f"immutable {field} changed")

    def _op(self, transfer_id: str) -> dict[str, Any]:
        try:
            return self.data["operations"][str(transfer_id)]
        except KeyError as err:
            raise TransferError("NOT_FOUND", "transfer operation not found") from err
