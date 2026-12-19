"""Runtime provider ownership, distinct from device/Morph authority records."""
import asyncio
from contextlib import contextmanager
from functools import wraps
from ._vendor.morph_sdk.transfer import DATA_KEY,TransferError

LIFETIME_KEY='morph_domain.frame_provider_lifetime'

class FrameProviderLifetime:
    def __init__(self,hass,manager,registrations):
        self.hass=hass;self.manager=manager;self.registrations=registrations;self.alive=True;self.tasks=set()
    def current(self):
        if not self.alive:return False
        if self.hass.data.get(LIFETIME_KEY) is not self or self.hass.data.get(DATA_KEY) is not self.manager:
            self.alive=False;return False
        for name,key in self.registrations:
            current=self.hass.services.async_services_for_domain('morph_domain').get(name);prior=self.hass.data.get(key)
            if not(type(prior) is tuple and len(prior)==2 and prior[0] is self.manager and prior[1] is current and current is not None):self.alive=False;return False
        return True

def require_provider_current(manager):
    selected=manager.hass.data.get(LIFETIME_KEY)
    if not isinstance(selected,FrameProviderLifetime) or selected.manager is not manager or not selected.current():
        raise TransferError('FRAME_PROVIDER_RETIRED','the actual registered Frame provider is not current')
    return selected

@contextmanager
def frame_operation(manager):
    selected=require_provider_current(manager);task=asyncio.current_task()
    if task is None:raise RuntimeError('actual provider task required')
    added=task not in selected.tasks
    if added:selected.tasks.add(task)
    try:yield selected
    finally:
        if added:selected.tasks.discard(task)
        if not selected.alive and not selected.tasks and selected.hass.data.get(LIFETIME_KEY) is selected:
            selected.hass.data.pop(LIFETIME_KEY,None)

def owned_frame_operation(function):
    @wraps(function)
    async def run(manager,*args,**kwargs):
        with frame_operation(manager):return await function(manager,*args,**kwargs)
    return run
