"""Admin boundary for an exact set of existing native Morph RPC services.

Uses public HA registration/event APIs. It preserves each native handler,
schema and response contract; it does not create a Frame identity or grant.
"""
import re
from homeassistant.core import callback
from homeassistant.const import EVENT_SERVICE_REGISTERED
from homeassistant.helpers.service import async_register_admin_service

class FrameNativeAdminGuard:
    def __init__(self,hass,names):
        self.hass=hass
        self.names=frozenset(names)
        if not self.names or any(type(name) is not str or not re.fullmatch(r'[a-z0-9_]{1,128}',name) for name in self.names):
            raise ValueError('exact native service names required')
        self._protected={}
        self._wrapping=set()
        self._unsubscribe=None

    @callback
    def _wrap(self,name):
        if name not in self.names or name in self._wrapping:return
        current=self.hass.services.async_services_for_domain('esphome').get(name)
        if current is None:
            self._protected.pop(name,None)
            return
        if self._protected.get(name) is current:return
        self._wrapping.add(name)
        try:
            async_register_admin_service(self.hass,'esphome',name,current.job.target,
                schema=current.schema,supports_response=current.supports_response,
                description_placeholders=current.description_placeholders)
            protected=self.hass.services.async_services_for_domain('esphome').get(name)
            if protected is None or protected is current:
                raise RuntimeError('native admin registration did not replace handler')
            self._protected[name]=protected
        except Exception:
            self._protected.pop(name,None)
            # A registration failure must not leave the exact private RPC
            # publicly callable. No unrelated native service is touched.
            self.hass.services.async_remove('esphome',name)
            raise
        finally:
            self._wrapping.discard(name)

    @callback
    def _registered(self,event):
        if event.data.get('domain')=='esphome':self._wrap(event.data.get('service'))

    @callback
    def start(self):
        if self._unsubscribe is None:
            # @callback dispatch is synchronous. Do not use deprecated
            # run_immediately or schedule a task that leaves an open window.
            self._unsubscribe=self.hass.bus.async_listen(EVENT_SERVICE_REGISTERED,self._registered)
        for name in sorted(self.names):self._wrap(name)

    @callback
    def protected(self,name):
        current=self.hass.services.async_services_for_domain('esphome').get(name)
        return self._unsubscribe is not None and current is not None and self._protected.get(name) is current

    # Deliberately no automatic unguard/restore on owner integration unload.
    # Removing a private controller must not expose its raw device RPCs.

GUARD_DATA_KEY="morph_domain.native_admin_guard"
NATIVE_FRAME_PREFIXES = set()  # No installation defaults.
NATIVE_OWNER_ACTIONS=("morph_transfer_freeze","morph_transfer_prepare_import","morph_transfer_import_fragment","morph_transfer_import_return","morph_transfer_request_return","morph_transfer_resume","sern_morph_read","sern_read","morph_window_update","sern_owner_ingest","sern_owner_read","sern_owner_revoke","sern_owner_refresh")

@callback
def ensure_frame_native_admin_guard(hass):
    names=frozenset(prefix+"_"+action for prefix in NATIVE_FRAME_PREFIXES for action in NATIVE_OWNER_ACTIONS)
    existing=hass.data.get(GUARD_DATA_KEY)
    if existing is not None:
        if not isinstance(existing,FrameNativeAdminGuard) or existing.hass is not hass :
            raise RuntimeError("native Frame guard ownership/configuration conflict")
        # Same accountable guard may protect newly added exact private actions;
        # never unguard/remove an existing name or accept a foreign owner.
        existing.names=existing.names|names
        existing.start()
        return existing
    if not names:return None
    guard=FrameNativeAdminGuard(hass,names)
    guard.start()
    hass.data[GUARD_DATA_KEY]=guard
    return guard
