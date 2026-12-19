"""Actual SDK owner observation delivered over the private native SERN road.

The request is a normal non-response HA action, avoiding ESPHome's outgoing
response callback retention. Replies contain the same complete nine-Core SERN.
No installed device is contacted by importing or registering this module.
"""
from __future__ import annotations
import asyncio,base64,hashlib,struct,zlib
from contextlib import nullcontext
from time import monotonic
import voluptuous as vol
from homeassistant.core import SupportsResponse
from homeassistant.helpers.service import async_register_admin_service
from .frame_existing_owner_state import select_existing_owner_for_read,emit_existing_owner_state
from .frame_native_admin_guard import FrameNativeAdminGuard,GUARD_DATA_KEY
from .native_readout import CHUNK,MAX_PAGE_FRAMES,read_native_state
from .migration import legacy_engine_enabled
from ._vendor.morph_sdk.transfer import TransferError
from .frame_provider_lifetime import owned_frame_operation,require_provider_current

# Existing source classifications, not a claim of two physical Pet Frames.
OWNER_TARGETS = {}  # Populated from validated config-entry options.
SERVICE='refresh_owner'
REGISTRATION='morph_domain.owner_delivery_registration'

def request_epoch(value):
    if type(value) is str and value.isascii() and value.isdecimal() and str(int(value))==value:value=int(value)
    if type(value) is not int or not 0<value<=2147483647:raise vol.Invalid('exact positive native request epoch required')
    return value

@owned_frame_operation
async def deliver_existing_owner(manager,*,morph_id,frame,return_id,request_epoch,lock_held=False):
    """Serialize actual selection, bounded delivery and installed-state readback.

    Revocation is tied to the admitted request epoch and cannot revoke a later
    source. The native watchdog also withdraws a pending unanswered request.
    """
    if legacy_engine_enabled(manager.hass):raise TransferError('ENGINE_CONFLICT','legacy Morph engine is active')
    request_epoch=globals()['request_epoch'](request_epoch)
    prefix=OWNER_TARGETS.get(frame)
    if not prefix:raise TransferError('WRONG_LINEAGE','no exact existing Frame source binding')
    names={key:prefix+'_sern_owner_'+key for key in ('ingest','read','revoke')}
    hass=manager.hass;guard=hass.data.get(GUARD_DATA_KEY)
    if not isinstance(guard,FrameNativeAdminGuard) or guard.hass is not hass or any(not guard.protected(name) for name in names.values()):
        raise TransferError('FRAME_OWNER_BOUNDARY_UNAVAILABLE','exact private native owner actions unavailable')
    if hass.services.supports_response('esphome',names['read'])!=SupportsResponse.ONLY:
        raise TransferError('FRAME_NATIVE_UPGRADE_REQUIRED','installed-owner read response contract differs')
    registrations={key:hass.services.async_services_for_domain('esphome').get(name) for key,name in names.items()}
    def transport_current():
        return all(guard.protected(name) and hass.services.async_services_for_domain('esphome').get(name) is registrations[key] for key,name in names.items())
    if lock_held and not manager.lock.locked():raise RuntimeError('actual SDK selection lock required')
    async with (nullcontext() if lock_held else manager.lock):
        selected=select_existing_owner_for_read(manager,morph_id,frame,return_id)
        if selected.checkpoint['source_frame']!=frame:raise TransferError('WRONG_LINEAGE','owner source differs')
        state=emit_existing_owner_state(selected);raw=state.raw;digest=hashlib.sha256(raw).hexdigest()
        count=(len(raw)+CHUNK-1)//CHUNK;seal=zlib.crc32(raw)&0xffffffff
        deadline=monotonic()+(4000 if len(raw)<=16384 else 4000+20*count)/1000
        def current():return manager.frame_provider_current() and selected.current() and transport_current()
        async def call(key,data,*,response=False):
            if not current():raise TransferError('OWNER_SELECTION_CHANGED','actual owner or native service changed')
            remaining=deadline-monotonic()
            if remaining<=0:raise TransferError('OWNER_READ_EXPIRED','existing whole-source read window expired')
            result=await asyncio.wait_for(hass.services.async_call('esphome',names[key],data,blocking=True,return_response=response),remaining)
            if not current():raise TransferError('OWNER_SELECTION_CHANGED','actual owner changed during delivery')
            return result
        attempted=False
        try:
            for first in range(0,count,MAX_PAGE_FRAMES):
                frames=[]
                for part in range(first,min(count,first+MAX_PAGE_FRAMES)):
                    offset=part*CHUNK
                    body=b'SRD\x01'+struct.pack('<III',len(raw),offset,seal)+raw[offset:offset+CHUNK]
                    frames.append(base64.b64encode(body).decode('ascii'))
                attempted=True
                await call('ingest',{'request_epoch':request_epoch,'whole_digest':digest,'data':frames})
            async def read(first,pin):return await call('read',{'first_part':first,'expected_digest':pin,'request_epoch':request_epoch},response=True)
            installed=await read_native_state(read,lambda:int(monotonic()*1000))
            if installed.raw!=raw or not current():raise TransferError('OWNER_INSTALL_MISMATCH','native startup did not acknowledge exact current owner')
            manager.metrics.record_storage_decision(performed=False)
        except BaseException:
            if attempted and transport_current():
                # Revoke only this request; never another source generation.
                try:await asyncio.wait_for(hass.services.async_call('esphome',names['revoke'],{'request_epoch':request_epoch},blocking=True),4)
                except (Exception,asyncio.CancelledError):pass
            raise

async def refresh_existing_owner_under_lock(manager,*,morph_id,frame,return_id):
    """Existing return transaction calls this without releasing its SDK lock.

    The native response is only the local transport request cursor. Complete
    ownership still comes from the actual saved SDK observation and readback.
    """
    if not manager.lock.locked():raise RuntimeError('actual return transaction lock required')
    require_provider_current(manager)
    prefix=OWNER_TARGETS.get(frame);hass=manager.hass
    if not prefix:raise TransferError('WRONG_LINEAGE','no exact existing Frame source binding')
    name=prefix+'_sern_owner_refresh';guard=hass.data.get(GUARD_DATA_KEY)
    if (not isinstance(guard,FrameNativeAdminGuard) or guard.hass is not hass or not guard.protected(name) or
        hass.services.supports_response('esphome',name)!=SupportsResponse.ONLY):
        raise TransferError('FRAME_OWNER_BOUNDARY_UNAVAILABLE','exact owner refresh cursor action unavailable')
    registered=hass.services.async_services_for_domain('esphome').get(name)
    response=await asyncio.wait_for(hass.services.async_call('esphome',name,{},blocking=True,return_response=True),4)
    require_provider_current(manager)
    if not guard.protected(name) or hass.services.async_services_for_domain('esphome').get(name) is not registered:
        raise TransferError('OWNER_SELECTION_CHANGED','native owner refresh service changed')
    if type(response) is not dict or set(response)!={'request_epoch'}:
        raise TransferError('INVALID_SCHEMA','exact native refresh cursor response required')
    epoch=request_epoch(response['request_epoch'])
    await deliver_existing_owner(manager,morph_id=morph_id,frame=frame,return_id=return_id,request_epoch=epoch,lock_held=True)

def register_existing_owner_delivery(hass,manager):
    current=hass.services.async_services_for_domain('morph_domain').get(SERVICE);prior=hass.data.get(REGISTRATION)
    if current is not None:
        if type(prior) is tuple and len(prior)==2 and prior[0] is manager and prior[1] is current:return
        raise RuntimeError('existing owner delivery service ownership conflict')
    async def handle(call):await deliver_existing_owner(manager,**call.data)
    schema=vol.Schema({vol.Required('morph_id'):vol.All(str,vol.Length(min=1,max=128)),
        vol.Required('frame'):vol.All(str,vol.Length(min=1,max=128)),
        vol.Optional('return_id',default=''):vol.All(str,vol.Length(max=128)),
        vol.Required('request_epoch'):request_epoch},extra=vol.PREVENT_EXTRA)
    async_register_admin_service(hass,'morph_domain',SERVICE,handle,schema=schema)
    current=hass.services.async_services_for_domain('morph_domain').get(SERVICE)
    if current is None:raise RuntimeError('owner delivery admin service not registered')
    hass.data[REGISTRATION]=(manager,current)
