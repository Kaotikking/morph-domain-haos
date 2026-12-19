"""One complete SERN native return on the existing SRD1 transport.

This sender never commits custody or resumes a Frame. The existing serialized
owner must select the prepared SDK snapshot and current native service profile.
"""
from __future__ import annotations
import asyncio,base64,hashlib,struct,zlib
from copy import deepcopy
from .complete_state import StateError
from .morph_snapshot_state import emit_complete_morph_snapshot
from .native_readout import CHUNK,MAX_PAGE_FRAMES

async def write_prepared_native_snapshot(snapshot,*,return_id,generation,call_prepare,call_fragment,current_source):
    if not callable(current_source) or not current_source():raise StateError("current_prepared_return_required")
    if not isinstance(return_id,str) or not return_id or len(return_id)>128 or type(generation) is not int or not 0<generation<=2147483647:
        raise StateError("invalid_native_return_selection")
    selected=deepcopy(snapshot)
    state=emit_complete_morph_snapshot(selected)
    raw=state.packet.raw
    digest=hashlib.sha256(raw).hexdigest()
    payload=selected["payload"]
    metadata={"return_id":return_id,"snapshot_digest":selected["sha256"],"generation":generation,
              "morph_id":payload["morph_core"]["root"]["identity"]["morph_id"],"whole_digest":digest}
    parts=(len(raw)+CHUNK-1)//CHUNK
    loop=asyncio.get_running_loop()
    deadline=loop.time()+(4000+20*parts if len(raw)>16384 else 4000)/1000
    async def selected_call(call,value):
        if not current_source():raise StateError("prepared_return_source_changed")
        remaining=deadline-loop.time()
        if remaining<=0:raise StateError("native_return_source_expired")
        try:await asyncio.wait_for(call(value),remaining)
        except TimeoutError as error:raise StateError("native_return_call_expired") from error
        if not current_source():raise StateError("prepared_return_source_changed")
    await selected_call(call_prepare,metadata)
    seal=zlib.crc32(raw)&0xffffffff
    batch=[]
    for offset in range(0,len(raw),CHUNK):
        frame=struct.pack("<4sIII",b"SRD\x01",len(raw),offset,seal)+raw[offset:offset+CHUNK]
        batch.append(base64.b64encode(frame).decode("ascii"))
        if len(batch)==MAX_PAGE_FRAMES or offset+CHUNK>=len(raw):
            await selected_call(call_fragment,list(batch))
            batch.clear()
    return {"whole_digest":digest,"bytes":len(raw),"parts":(len(raw)+CHUNK-1)//CHUNK}
