"""Configuration flow for MorphDomain."""

import json
import voluptuous as vol
from homeassistant.core import callback
from homeassistant import config_entries
from .frame_bindings import validate_frame_bindings

from .const import DOMAIN
from .migration import legacy_engine_enabled


class MorphDomainConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create the single local MorphDomain instance."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return MorphDomainOptionsFlow()


    async def async_step_user(self, user_input=None):
        """Install locally with no external credentials."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if legacy_engine_enabled(self.hass):
            return self.async_abort(reason="legacy_engine_active")
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="MorphDomain", data={})



class MorphDomainOptionsFlow(config_entries.OptionsFlowWithReload):
    """Installation-owned native bindings, stored outside the HACS source tree."""

    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                raw = user_input["frame_bindings"]
                if type(raw) is not str or len(raw) > 65536:
                    raise ValueError("bounded JSON text required")
                def unique_pairs(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError("duplicate binding key")
                        result[key] = value
                    return result
                parsed = json.loads(raw, object_pairs_hook=unique_pairs)
                validated = validate_frame_bindings(parsed)
            except (KeyError, TypeError, ValueError):
                errors["base"] = "invalid_frame_bindings"
            else:
                return self.async_create_entry(title="", data={**self.config_entry.options, "frame_bindings": validated})
        return self.async_show_form(step_id="init", errors=errors, data_schema=vol.Schema({
            vol.Required("frame_bindings", default=json.dumps(self.config_entry.options.get("frame_bindings", {}), indent=2)): str,
        }))
