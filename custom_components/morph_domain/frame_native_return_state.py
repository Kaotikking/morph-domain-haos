"""Read actual native return selectors from the existing whole SERN catalog.

This is observation of native globals, never custody or owner admission. It
avoids guessed/new HA entity IDs and retains the complete canonical packet.
"""
import re
from collections.abc import Mapping
from time import monotonic
from homeassistant.core import SupportsResponse
from .native_readout import read_native_state
from .frame_native_admin_guard import FrameNativeAdminGuard,GUARD_DATA_KEY
from ._vendor.morph_sdk.transfer import TransferError

async def read_native_return_state(hass,contract,*,provider_current):
    service=contract.get('native_state_service');guard=hass.data.get(GUARD_DATA_KEY)
    registered=hass.services.async_services_for_domain('esphome').get(service)
    def current():return callable(provider_current) and provider_current() and isinstance(guard,FrameNativeAdminGuard) and guard.hass is hass and guard.protected(service) and hass.services.async_services_for_domain('esphome').get(service) is registered
    if not current() or hass.services.supports_response('esphome',service)!=SupportsResponse.ONLY:
        raise TransferError('FRAME_OWNER_BOUNDARY_UNAVAILABLE','exact private full-SERN state reader unavailable')
    async def page(first,pin):
        if not current():raise TransferError('OWNER_SELECTION_CHANGED','native service changed')
        result=await hass.services.async_call('esphome',service,{'first_part':first,'expected_digest':pin},blocking=True,return_response=True)
        if not current():raise TransferError('OWNER_SELECTION_CHANGED','native service changed during read')
        return result
    packet=await read_native_state(page,lambda:int(monotonic()*1000));root=packet.cores['root']
    identity=root.get('identity',{})
    if (not isinstance(identity,Mapping) or identity.get('participant_id')!=contract.get('native_participant') or
        root.get('message_class')!='STATE' or root.get('authority')!='none'):
        raise TransferError('WRONG_LINEAGE','native observation is not the exact existing Frame participant')
    observations=packet.cores['knowledge'].get('observations',{})
    if not isinstance(observations,Mapping):raise TransferError('INVALID_SCHEMA','native observations map required')
    returned=observations.get('Morph Return')
    fields={'evidence','frozen','phase','generation','pending_return_id','pending_digest','last_receipt_digest','pending_generation'}
    if not isinstance(returned,Mapping) or set(returned)!=fields or returned['evidence']!='native_globals':
        raise TransferError('FRAME_NATIVE_STATE_UNAVAILABLE','complete actual native return observation unavailable')
    state=returned['phase'];request=returned['pending_return_id']
    if (type(state) is not str or re.fullmatch('[A-Z_]{1,32}',state) is None or type(returned['frozen']) is not bool or
        any(type(returned[key]) is not int or not 0<=returned[key]<=2147483647 for key in ('generation','pending_generation')) or
        type(request) is not str or len(request)>80 or '\0' in request or
        any(type(returned[key]) is not str or len(returned[key])>80 or '\0' in returned[key] for key in ('pending_digest','last_receipt_digest')) or not current()):
        raise TransferError('INVALID_SCHEMA','exact native phase/generation/request required')
    return {'phase':state,'generation':returned['generation'],'frozen':returned['frozen'],'return_id':request,
        'pending_digest':returned['pending_digest'],'last_digest':returned['last_receipt_digest'],'pending_generation':returned['pending_generation']}

def require_native_phase(observed,phase):
    if observed['phase']!=phase:
        raise TransferError('FRAME_NOT_READY','native phase does not match the requested completed transition')
    return observed['phase']
