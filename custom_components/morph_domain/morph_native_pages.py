"""Existing SRD1 transport pages for the current owner's one complete SERN state.

Native page receipts are transport metadata, never a second application packet,
a custody operation, an archive export, or a device command.
"""
from __future__ import annotations
import base64,hashlib,struct,zlib
from .complete_state import StateError
from .native_readout import CHUNK,MAX_PAGE_FRAMES
from .morph_manager_export import export_manager_current_morph

async def export_manager_current_page(manager,morph_id,first_part,packet_sha256):
    if type(first_part) is not int or first_part<0 or type(packet_sha256) is not str:
        raise StateError("native_page_selector_invalid")
    if first_part==0:
        if packet_sha256:
            raise StateError("native_initial_pin_must_be_empty")
    elif len(packet_sha256)!=64 or any(c not in "0123456789abcdef" for c in packet_sha256):
        raise StateError("native_content_pin_required")
    exported=await export_manager_current_morph(manager,morph_id)
    packet=exported.state.packet.raw
    digest=hashlib.sha256(packet).hexdigest()
    if first_part and packet_sha256!=digest:
        raise StateError("native_owner_state_changed")
    parts=(len(packet)+CHUNK-1)//CHUNK
    if first_part>=parts:
        raise StateError("native_page_out_of_range")
    crc=zlib.crc32(packet)&0xffffffff
    frames=[]
    for part in range(first_part,min(parts,first_part+MAX_PAGE_FRAMES)):
        offset=part*CHUNK
        frame=b"SRD\x01"+struct.pack("<III",len(packet),offset,crc)+packet[offset:offset+CHUNK]
        frames.append(base64.b64encode(frame).decode("ascii"))
    return {"frames":frames,"packet_sha256":digest}
