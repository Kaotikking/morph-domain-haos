"""Own actual provider admin service registrations across setup/unload."""
from .frame_owner_page_service import SERVICE as PAGE,REGISTRATION as PAGE_OWNER,register_existing_owner_page_service
from .frame_owner_delivery import SERVICE as DELIVERY,REGISTRATION as DELIVERY_OWNER,register_existing_owner_delivery
import asyncio
from .frame_provider_lifetime import LIFETIME_KEY,FrameProviderLifetime

def unregister_frame_owner_services(hass,manager):
    lifetime=hass.data.get(LIFETIME_KEY)
    if isinstance(lifetime,FrameProviderLifetime) and lifetime.manager is manager:lifetime.alive=False
    for name,key in ((PAGE,PAGE_OWNER),(DELIVERY,DELIVERY_OWNER)):
        current=hass.services.async_services_for_domain('morph_domain').get(name);prior=hass.data.get(key)
        if type(prior) is tuple and len(prior)==2 and prior[0] is manager and prior[1] is current and current is not None:
            hass.services.async_remove('morph_domain',name);hass.data.pop(key,None)

async def async_unregister_frame_owner_services(hass,manager):
    lifetime=hass.data.get(LIFETIME_KEY);unregister_frame_owner_services(hass,manager)
    if isinstance(lifetime,FrameProviderLifetime) and lifetime.manager is manager:
        # Retire synchronously, then let already-issued native/atomic-store
        # calls settle. Do not cancel and pretend an executor write was undone.
        tasks=[task for task in tuple(lifetime.tasks) if task is not asyncio.current_task()]
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        if not lifetime.tasks and hass.data.get(LIFETIME_KEY) is lifetime:hass.data.pop(LIFETIME_KEY,None)

def register_frame_owner_services(hass,manager):
    lifetime=hass.data.get(LIFETIME_KEY)
    if lifetime is not None and (not isinstance(lifetime,FrameProviderLifetime) or lifetime.manager is not manager or (not lifetime.alive and lifetime.tasks)):
        raise RuntimeError('existing Frame provider lifetime has not settled')
    for name,key in ((PAGE,PAGE_OWNER),(DELIVERY,DELIVERY_OWNER)):
        current=hass.services.async_services_for_domain('morph_domain').get(name);prior=hass.data.get(key)
        if current is not None and not (type(prior) is tuple and len(prior)==2 and prior[0] is manager and prior[1] is current):
            raise RuntimeError('existing owner admin service ownership conflict')
    try:
        register_existing_owner_page_service(hass,manager);register_existing_owner_delivery(hass,manager)
        if lifetime is None or not lifetime.alive:
            lifetime=FrameProviderLifetime(hass,manager,((PAGE,PAGE_OWNER),(DELIVERY,DELIVERY_OWNER)))
            hass.data[LIFETIME_KEY]=lifetime
        manager.frame_provider_current=lifetime.current
    except Exception:
        unregister_frame_owner_services(hass,manager)
        raise
