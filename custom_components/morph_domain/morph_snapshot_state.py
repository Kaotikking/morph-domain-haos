"""Whole native Frame state carried inside the one canonical nine-Core SERN.

The native snapshot context is data under Knowledge, not a second wire packet,
a new transfer format, or a grant. Original Core state is recoverable exactly.
"""
from __future__ import annotations
from copy import deepcopy
import json
from dataclasses import dataclass
from typing import Any
from .complete_state import CORES,MAX_BYTES,StateError,parse_complete_state
from .morph_state import CompleteMorphState,_plain
from ._vendor.morph_sdk.transfer import MORPH_CORE_LIFE_SCHEMA,validate_snapshot
from ._vendor.morph_sdk.morph_core import validate_nine_core

NATIVE_FRAME_STATE="native_frame_snapshot"

@dataclass(frozen=True)
class CompleteMorphSnapshot(CompleteMorphState):
    def snapshot(self)->dict[str,Any]:
        core={"schema":"serein.morph-nine-core.v1",**{name:_plain(self.packet.cores[name]) for name in CORES}}
        knowledge=core["knowledge"]
        if type(knowledge) is not dict or type(knowledge.get("learned")) is not dict:
            raise StateError("native_snapshot_knowledge_object_required")
        learned=knowledge["learned"]
        context=learned.pop(NATIVE_FRAME_STATE,None)
        if type(context) is not dict or set(context)!={"schema","payload","sha256"}:
            raise StateError("complete_native_snapshot_context_required")
        if context["schema"]!=MORPH_CORE_LIFE_SCHEMA:
            raise StateError("whole_nine_core_snapshot_required")
        if type(context["payload"]) is not dict or "morph_core" in context["payload"]:
            raise StateError("native_context_cannot_replace_core")
        result={"schema":context["schema"],"payload":{**context["payload"],"morph_core":core},"sha256":context["sha256"]}
        validate_snapshot(result)
        return result
    def sdk_state(self)->dict[str,Any]:
        return self.snapshot()["payload"]["morph_core"]

def emit_complete_morph_snapshot(source:dict[str,Any])->CompleteMorphSnapshot:
    validate_snapshot(source)
    selected=deepcopy(source)
    core=selected["payload"].get("morph_core")
    if type(core) is not dict:
        raise StateError("whole_nine_core_snapshot_required")
    validate_nine_core(core)
    learned=core["knowledge"]["learned"]
    if NATIVE_FRAME_STATE in learned:
        raise StateError("native_snapshot_context_key_collision")
    # All native fields are retained: engine extension, clock, portable memories,
    # behavior and every present/future payload value, with no q8-only projection.
    learned[NATIVE_FRAME_STATE]={"schema":selected["schema"],"sha256":selected["sha256"],"payload":{k:v for k,v in selected["payload"].items() if k!="morph_core"}}
    # SDK limits apply to the original stored Core. The native transport context
    # must not consume one of its32 learned-data slots or discard a full slot.
    try:
        raw=json.dumps({name:core[name] for name in CORES},ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf-8",errors="strict")
    except (ValueError,TypeError,UnicodeError,RecursionError) as error:
        raise StateError("native_snapshot_not_serializable") from error
    if len(raw)>MAX_BYTES:raise StateError("body_limit")
    packet=parse_complete_state(raw)
    result=CompleteMorphSnapshot(packet)
    if result.snapshot()!=source:
        raise StateError("native_snapshot_roundtrip_changed_data")
    return result

def read_complete_morph_snapshot(raw:bytes,*,expected_snapshot:dict[str,Any])->CompleteMorphSnapshot:
    expected=deepcopy(expected_snapshot)
    expected_digest=validate_snapshot(expected)
    result=CompleteMorphSnapshot(parse_complete_state(raw))
    candidate=result.snapshot()
    if validate_snapshot(candidate)!=expected_digest or candidate!=expected:
        raise StateError("native_checkpoint_selection_changed")
    return result
