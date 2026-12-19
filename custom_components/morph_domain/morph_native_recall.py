"""Complete frozen Frame recall using the existing SDK and one SERN body."""
from copy import deepcopy
from .complete_state import parse_complete_state,StateError
from .morph_snapshot_state import CompleteMorphSnapshot
from .native_readout import read_native_state
from ._vendor.morph_sdk.transfer import validate_snapshot,TransferError,_frame_extension_successor,_frame_extension_core_consistency
from ._vendor.morph_sdk.morph_core import verify_successor

def validate_frame_successor(previous,candidate,*,founder_id,engine_version):
    validate_snapshot(previous);validate_snapshot(candidate)
    a,b=previous["payload"],candidate["payload"]
    if set(a)!=set(b):raise StateError("native_payload_fields_changed")
    mutable={"arousal_q8","security_q8","curiosity_q8","social_q8","fatigue_q8","food_q8","water_q8","play_q8","rest_q8","attention_q8","behavior","saved_epoch_seconds","memories","engine_extension","morph_core"}
    if any(a[k]!=b[k] for k in a.keys()-mutable):raise StateError("opaque_native_payload_changed")
    if b["saved_epoch_seconds"]<a["saved_epoch_seconds"]:raise StateError("native_clock_regression")
    verify_successor(a["morph_core"],b["morph_core"])
    _frame_extension_successor(a["engine_extension"],b["engine_extension"],founder_id,engine_version)
    _frame_extension_core_consistency(previous,candidate)

async def read_frozen_frame_snapshot(call_page,monotonic_ms,*,previous_snapshot,founder_id,engine_version,current_source):
    if not callable(current_source) or not current_source():raise StateError("current_frozen_source_required")
    previous=deepcopy(previous_snapshot);validate_snapshot(previous)
    async def selected_page(part,digest):
        if not current_source():raise StateError("frozen_source_changed")
        page=await call_page(part,digest)
        if not current_source():raise StateError("frozen_source_changed")
        return page
    packet=await read_native_state(selected_page,monotonic_ms)
    if not current_source():raise StateError("frozen_source_changed")
    snapshot=CompleteMorphSnapshot(parse_complete_state(packet.raw)).snapshot()
    validate_frame_successor(previous,snapshot,founder_id=founder_id,engine_version=engine_version)
    if not current_source():raise StateError("frozen_source_changed")
    return snapshot
