"""MorphDomain: a removable HAOS habitat for Serein Morphs."""

from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from .const import DOMAIN
from .morph_habitat import HABITAT_DATA_KEY, async_setup_morph_habitat
from .morph_transfer import DATA_KEY, async_setup_morph_transfer
from .migration import legacy_engine_enabled
from .native_entities import MorphNativeRegistry, NATIVE_REGISTRY_KEY

PLATFORMS = (Platform.SENSOR, Platform.BUTTON)
CARD_PATH = "/morph-domain-assets/morph-domain-panel.js"

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Load MorphDomain without claiming authority over any Morph."""
    if legacy_engine_enabled(hass):
        # Two active life engines may never share or fork Morph authority.
        return False
    from .frame_bindings import apply_frame_bindings
    apply_frame_bindings(entry.options.get("frame_bindings", {}))
    await async_setup_morph_transfer(hass)
    await async_setup_morph_habitat(hass)
    native = MorphNativeRegistry(hass, entry)
    hass.data[NATIVE_REGISTRY_KEY] = native
    await native.async_start()
    if not hass.data.get("morph_domain_card_registered"):
        await hass.http.async_register_static_paths([
            StaticPathConfig(CARD_PATH, str(Path(__file__).parent / "frontend" / "morph-domain-panel.js"), False)
        ])
        hass.data["morph_domain_card_registered"] = True
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload entities and periodic work; durable Morph state remains stored."""
    from .frame_owner_services import async_unregister_frame_owner_services
    await async_unregister_frame_owner_services(hass,hass.data.get(DATA_KEY))
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unloaded:
        return False
    runtime = hass.data.pop(HABITAT_DATA_KEY, None)
    cancel = runtime.get("cancel") if isinstance(runtime, dict) else runtime
    if cancel is not None:
        cancel()
    native = hass.data.pop(NATIVE_REGISTRY_KEY, None)
    if native is not None and native.cancel is not None:
        native.cancel()
    hass.services.async_remove(DOMAIN, "morph_place")
    hass.services.async_remove(DOMAIN, "morph_care")
    hass.data.pop(DATA_KEY, None)
    return True


