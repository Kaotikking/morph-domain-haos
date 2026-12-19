"""Existing HA admin/native response road for the owner's one complete SERN.

The response is the already established SRD1 transport page (frames and content
pin), not another application packet. Uses HA's native admin-service boundary;
no custom user/permission exception, credential, issuer or actor is created.
"""
from __future__ import annotations
import base64,hashlib,re,struct,zlib
from homeassistant.core import SupportsResponse
from homeassistant.helpers.service import async_register_admin_service
import voluptuous as vol
from .native_readout import CHUNK,MAX_PAGE_FRAMES
from .frame_existing_owner_state import select_existing_owner_for_read,emit_existing_owner_state
from ._vendor.morph_sdk.transfer import TransferError
from .migration import legacy_engine_enabled

SERVICE='current_owner_page'
REGISTRATION='morph_domain.current_owner_page_registration'

def page_index(value):
    if type(value) is str and re.fullmatch(r'0|[1-9][0-9]{0,5}',value):value=int(value)
    if type(value) is not int or not 0<=value<=4096:raise vol.Invalid('exact bounded native page index required')
    return value

async def read_existing_owner_page(manager,*,morph_id,frame,return_id,first_part,packet_sha256):
    if legacy_engine_enabled(manager.hass):raise TransferError('ENGINE_CONFLICT','legacy Morph engine is active')
    if (type(morph_id) is not str or not morph_id or type(frame) is not str or not frame or
            type(return_id) is not str or type(first_part) is not int or first_part<0 or type(packet_sha256) is not str):
        raise TransferError('INVALID_SCHEMA','exact owner page selection required')
    if ((first_part==0 and packet_sha256) or
            (first_part and not re.fullmatch('[0-9a-f]{64}',packet_sha256))):
        raise TransferError('INVALID_SCHEMA','initial empty pin or exact continuation pin required')
    async with manager.lock:
        selected=select_existing_owner_for_read(manager,morph_id,frame,return_id)
        if selected.checkpoint['source_frame']!=frame:
            raise TransferError('WRONG_LINEAGE','owner page requested for another Frame')
        state=emit_existing_owner_state(selected);raw=state.raw;digest=hashlib.sha256(raw).hexdigest()
        if first_part and packet_sha256!=digest:raise TransferError('OWNER_SELECTION_CHANGED','exact owner bytes/revision changed')
        count=(len(raw)+CHUNK-1)//CHUNK
        if first_part>=count:raise TransferError('INVALID_SCHEMA','owner page out of range')
        seal=zlib.crc32(raw)&0xffffffff;frames=[]
        for part in range(first_part,min(count,first_part+MAX_PAGE_FRAMES)):
            offset=part*CHUNK;chunk=b'SRD\x01'+struct.pack('<III',len(raw),offset,seal)+raw[offset:offset+CHUNK]
            frames.append(base64.b64encode(chunk).decode('ascii'))
        if not selected.current():raise TransferError('OWNER_SELECTION_CHANGED','owner source changed before response')
        manager.metrics.record_storage_decision(performed=False)
        return {'frames':frames,'packet_sha256':digest}

def register_existing_owner_page_service(hass,manager):
    current=hass.services.async_services_for_domain('morph_domain').get(SERVICE)
    prior=hass.data.get(REGISTRATION)
    if current is not None:
        if type(prior) is tuple and len(prior)==2 and prior[0] is manager and prior[1] is current:return
        raise RuntimeError('existing owner page service ownership conflict')
    async def handle(call):return await read_existing_owner_page(manager,**call.data)
    schema=vol.Schema({vol.Required('morph_id'):vol.All(str,vol.Length(min=1,max=128)),
        vol.Required('frame'):vol.All(str,vol.Length(min=1,max=128)),vol.Optional('return_id',default=''):vol.All(str,vol.Length(max=128)),
        vol.Required('first_part'):page_index,vol.Required('packet_sha256'):vol.All(str,vol.Length(max=64))},extra=vol.PREVENT_EXTRA)
    async_register_admin_service(hass,'morph_domain',SERVICE,handle,schema=schema,supports_response=SupportsResponse.ONLY)
    registered=hass.services.async_services_for_domain('morph_domain').get(SERVICE)
    if registered is None:raise RuntimeError('existing owner page admin service not registered')
    hass.data[REGISTRATION]=(manager,registered)
