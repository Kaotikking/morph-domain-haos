"""Read-only Frame presentation on the one complete nine-Core SERN packet.

Window metadata belongs to UI. It is not a second wire envelope, custody,
local-life permission or a replacement for any source Morph field. Removing
only this reserved UI addition reconstructs the exact original SDK snapshot.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime
import asyncio,base64,hashlib,json,struct,zlib
from .complete_state import CORES,StateError,parse_complete_state
from .morph_state import _plain
from .morph_snapshot_state import CompleteMorphSnapshot,emit_complete_morph_snapshot
from .native_readout import CHUNK,MAX_PAGE_FRAMES
from ._vendor.morph_sdk.transfer import validate_snapshot
from ._vendor.morph_engine.morph_window import build_morph_window

UI_WINDOW='native_frame_window'

def emit_native_window(snapshot:dict,status:dict,operations:dict,now:datetime,*,current_source):
    """Project actual locked owner data, retaining every original source Core.

    current_source is supplied by the actual serialized manager operation;
    neither this constructor nor presentation data can grant authority.
    """
    if not callable(current_source) or current_source() is not True:
        raise StateError('current_window_owner_required')
    if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise StateError('timezone_aware_window_clock_required')
    original=deepcopy(snapshot)
    digest=validate_snapshot(original)
    if status.get('snapshot_digest')!=digest:
        raise StateError('window_snapshot_selection_changed')
    complete=emit_complete_morph_snapshot(original)
    state={name:_plain(complete.packet.cores[name]) for name in CORES}
    identity=original['payload']['morph_core']['root']['identity']['morph_id']
    if status.get('morph_id')!=identity or UI_WINDOW in state['ui']:
        raise StateError('window_identity_or_reserved_ui_collision')
    local_view=build_morph_window(deepcopy(status),deepcopy(operations),now)
    # The historical builder remains a local renderer. Its schema labels are
    # never serialized as an application envelope or accepted by this receiver.
    local_view.pop('schema')
    local_view['avatar'].pop('schema')
    local_view['native_payload_digest']=original['sha256']
    local_view['issued_epoch']=int(now.timestamp())
    local_view['expires_epoch']=local_view['issued_epoch']+300
    state['ui'][UI_WINDOW]=local_view
    raw=json.dumps(state,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')
    result=parse_complete_state(raw)
    recovered,_=read_native_window(result.raw)
    if recovered!=original or current_source() is not True:
        raise StateError('window_source_changed')
    return result

def read_native_window(raw:bytes):
    """Recover original whole source separately from read-only UI metadata.

    This packet is for presentation. Passing it directly as a changed Morph
    checkpoint is invalid; only the recovered exact source may enter the
    separate existing SDK/custody admission path.
    """
    state=parse_complete_state(raw)
    values={name:_plain(state.cores[name]) for name in CORES}
    if type(values['ui']) is not dict:
        raise StateError('window_ui_object_required')
    view=values['ui'].pop(UI_WINDOW,None)
    if type(view) is not dict or 'schema' in view:
        raise StateError('canonical_window_ui_required')
    original_raw=json.dumps(values,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')
    source=CompleteMorphSnapshot(parse_complete_state(original_raw)).snapshot()
    identity=source['payload']['morph_core']['root']['identity']['morph_id']
    if (view.get('morph_id')!=identity or view.get('snapshot_digest')!=validate_snapshot(source)
            or view.get('native_payload_digest')!=source['sha256']):
        raise StateError('window_source_binding_changed')
    issued,expires=view.get('issued_epoch'),view.get('expires_epoch')
    if type(issued) is not int or type(expires) is not int or issued<0 or expires-issued!=300:
        raise StateError('window_time_bounds_required')
    return source,view

async def write_native_window(state,*,call_fragment,current_source):
    """Existing SRD1 transport only; one complete SERN body, no legacy fallback.

    Native API arguments are transport correlation, not another state packet.
    The caller must bind the exact target/admin service and real owner epoch.
    """
    if not callable(call_fragment) or not callable(current_source):
        raise StateError('exact_window_transport_and_source_required')
    read_native_window(state.raw)
    raw=state.raw;digest=hashlib.sha256(raw).hexdigest();seal=zlib.crc32(raw)&0xffffffff
    parts=(len(raw)+CHUNK-1)//CHUNK
    loop=asyncio.get_running_loop();deadline=loop.time()+(4000+20*parts if len(raw)>16384 else 4000)/1000
    async def current():
        remaining=deadline-loop.time()
        if remaining<=0:raise StateError('window_transport_expired')
        value=current_source()
        if hasattr(value,'__await__'):
            try:value=await asyncio.wait_for(value,remaining)
            except TimeoutError as error:raise StateError('window_owner_check_expired') from error
        if loop.time()>=deadline:raise StateError('window_transport_expired')
        return value is True
    batch=[]
    for offset in range(0,len(raw),CHUNK):
        frame=struct.pack('<4sIII',b'SRD\x01',len(raw),offset,seal)+raw[offset:offset+CHUNK]
        batch.append(base64.b64encode(frame).decode('ascii'))
        if len(batch)==MAX_PAGE_FRAMES or offset+CHUNK>=len(raw):
            if not await current():raise StateError('window_source_changed_before_delivery')
            remaining=deadline-loop.time()
            if remaining<=0:raise StateError('window_transport_expired')
            try:await asyncio.wait_for(call_fragment({'whole_digest':digest,'data':list(batch)}),remaining)
            except TimeoutError as error:raise StateError('window_transport_expired') from error
            if not await current():raise StateError('window_source_changed_after_delivery')
            batch.clear()
    return {'whole_digest':digest,'bytes':len(raw),'parts':parts}
