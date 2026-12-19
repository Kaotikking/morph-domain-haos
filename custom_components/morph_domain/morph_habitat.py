"""Home Assistant API, service, scheduler, and SERN adapter for MorphDomain."""

from __future__ import annotations

from datetime import UTC, datetime
import logging
import uuid
from typing import Any

import voluptuous as vol
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service import async_register_admin_service

from .morph_transfer import DATA_KEY, MorphTransferManager, TransferError
from .http_policy import admin_authorized
from .frame_native_admin_guard import ensure_frame_native_admin_guard
from .sern import SernStateError, validate_sern_state
from ._vendor.morph_engine.habitat import *


_LOGGER = logging.getLogger(__name__)


class MorphSernView(HomeAssistantView):
    """Validate the sole whole SERN state without moving custody."""

    url = "/api/morph-domain/v1/sern/validate"
    name = "api:morph-domain:v1:sern:validate"
    requires_auth = True

    async def post(self, request: Any) -> Any:
        try:
            state = validate_sern_state(await request.read())
            return self.json({
                "ok": True,
                "format": "SERN",
                "digest": state.packet.sha256,
                "lineage_generation": state.sdk_state()["root"]["identity"]["generation"],
                "custody_changed": False,
            })
        except SernStateError as err:
            return self.json(
                {"ok": False, "error": {"code": err.code, "message": str(err)}},
                status_code=400,
            )
        except (TypeError, ValueError):
            return self.json(
                {"ok": False, "error": {"code": "INVALID_REQUEST", "message": "request is invalid"}},
                status_code=400,
            )


class MorphHabitatView(HomeAssistantView):
    url = "/api/morph-domain/v1/habitat/{action}"
    name = "api:morph-domain:v1:habitat"
    requires_auth = True

    async def post(self, request: Any, action: str) -> Any:
        if not admin_authorized("habitat", action, request.get("hass_user")):
            return self.json({"ok": False, "error": {"code": "ADMIN_REQUIRED", "message": "administrator authority is required"}}, status_code=403)
        manager: MorphTransferManager = request.app["hass"].data[DATA_KEY]
        try:
            body = await request.json()
            if action in {"game-start", "game-move"}:
                # The operator identity comes from HAOS authentication, never
                # from a client-supplied game packet.
                if "operator_id" in body:
                    raise ValueError("operator identity is server-bound")
                body["operator_id"] = request["hass_user"].id
            if action == "return-frame":
                result = await manager.return_to_frame(body)
            elif action == "recall-frame":
                result = await manager.recall_from_frame(body)
            else:
                result = await manager.handle_habitat(action, body)
            response=self.json({"ok": True, "result": result})
            if action=="window":response.headers["Cache-Control"]="no-store"
            return response
        except TransferError as err:
            return self.json({"ok": False, "error": {"code": err.code, "message": str(err)}}, status_code=409)
        except (TypeError, ValueError):
            return self.json({"ok": False, "error": {"code": "INVALID_REQUEST", "message": "request is invalid"}}, status_code=400)


class MorphHabitatStatusView(HomeAssistantView):
    """Authenticated, side-effect-free status of one known Morph."""

    url = "/api/morph-domain/v1/habitat/status/{morph_id}"
    name = "api:morph-domain:v1:habitat:status:get"
    requires_auth = True

    async def get(self, request: Any, morph_id: str) -> Any:
        manager: MorphTransferManager = request.app["hass"].data[DATA_KEY]
        try:
            result = await manager.handle_habitat("status", {"morph_id": morph_id})
            return self.json({"ok": True, "result": result})
        except TransferError as err:
            return self.json({"ok": False, "error": {"code": err.code, "message": str(err)}}, status_code=409)


class MorphHabitatListView(HomeAssistantView):
    """Authenticated, side-effect-free roster for resolving canonical Morph IDs."""

    url = "/api/morph-domain/v1/habitat/list"
    name = "api:morph-domain:v1:habitat:list:get"
    requires_auth = True

    async def get(self, request: Any) -> Any:
        manager: MorphTransferManager = request.app["hass"].data[DATA_KEY]
        try:
            result = await manager.handle_habitat("list", {})
            return self.json({"ok": True, "result": result})
        except TransferError as err:
            return self.json({"ok": False, "error": {"code": err.code, "message": str(err)}}, status_code=409)


class MorphHabitatHistoryView(HomeAssistantView):
    """Authenticated, side-effect-free bounded habitat history."""

    url = "/api/morph-domain/v1/habitat/history/{morph_id}"
    name = "api:morph-domain:v1:habitat:history:get"
    requires_auth = True

    async def get(self, request: Any, morph_id: str) -> Any:
        manager: MorphTransferManager = request.app["hass"].data[DATA_KEY]
        try:
            result = await manager.handle_habitat("history", {"morph_id": morph_id})
            return self.json({"ok": True, "result": result})
        except TransferError as err:
            return self.json({"ok": False, "error": {"code": err.code, "message": str(err)}}, status_code=409)


class MorphWindowView(HomeAssistantView):
    """Authenticated, side-effect-free consumer projection for a dedicated frame."""

    url = "/api/morph-domain/v1/window/{morph_id}"
    name = "api:morph-domain:v1:window:get"
    requires_auth = True

    async def get(self, request: Any, morph_id: str) -> Any:
        if not admin_authorized("habitat", "window", request.get("hass_user")):
            return self.json({"ok":False,"error":{"code":"ADMIN_REQUIRED","message":"full canonical Window state requires administrator authority"}},status_code=403)
        manager: MorphTransferManager = request.app["hass"].data[DATA_KEY]
        try:
            result = await manager.handle_habitat("window", {"morph_id": morph_id})
            response=self.json({"ok": True, "result": result})
            response.headers["Cache-Control"]="no-store"
            return response
        except TransferError as err:
            return self.json({"ok": False, "error": {"code": err.code, "message": str(err)}}, status_code=409)


class MorphHabitatRuntimeView(HomeAssistantView):
    """Authenticated scheduler witness; reading it never advances Morph life."""

    url = "/api/morph-domain/v1/habitat/runtime"
    name = "api:morph-domain:v1:habitat:runtime:get"
    requires_auth = True

    async def get(self, request: Any) -> Any:
        state = request.app["hass"].data.get(HABITAT_DATA_KEY, {})
        return self.json({"ok": True, "result": {
            "registered": bool(state),
            "last_started_at": state.get("last_started_at") if isinstance(state, dict) else None,
            "last_succeeded_at": state.get("last_succeeded_at") if isinstance(state, dict) else None,
            "last_error": state.get("last_error") if isinstance(state, dict) else None,
        }})


async def async_setup_morph_habitat(hass: HomeAssistant) -> None:
    ensure_frame_native_admin_guard(hass)
    if HABITAT_DATA_KEY in hass.data:
        return
    hass.http.register_view(MorphHabitatView)
    hass.http.register_view(MorphHabitatStatusView)
    hass.http.register_view(MorphHabitatListView)
    hass.http.register_view(MorphHabitatHistoryView)
    hass.http.register_view(MorphWindowView)
    hass.http.register_view(MorphHabitatRuntimeView)
    hass.http.register_view(MorphSernView)
    async def handle_place(call: Any) -> None:
        await hass.data[DATA_KEY].handle_habitat("place", {
            "schema": HABITAT_SCHEMA,
            "event_id": call.context.id or str(uuid.uuid4()),
            "morph_id": call.data["morph_id"],
            "place": call.data["place"],
        })

    async def handle_care(call: Any) -> None:
        await hass.data[DATA_KEY].handle_habitat("care", {
            "schema": HABITAT_SCHEMA,
            "event_id": call.context.id or str(uuid.uuid4()),
            "morph_id": call.data["morph_id"],
            "action": call.data["action"],
        })

    async def handle_return_to_birth_frame(call: Any) -> None:
        manager = hass.data[DATA_KEY]
        morph_id = str(call.data["morph_id"])
        morph = manager.ledger.data.get("morphs", {}).get(morph_id)
        if morph is None:
            raise TransferError("NOT_FOUND", "Morph is not admitted")
        await manager.return_to_frame({
            "schema": HABITAT_SCHEMA,
            "morph_id": morph_id,
            "target_frame": morph.get("source_frame"),
        })

    async def handle_recall_to_horizon(call: Any) -> None:
        manager = hass.data[DATA_KEY]
        morph_id = str(call.data["morph_id"])
        morph = manager.ledger.data.get("morphs", {}).get(morph_id)
        if morph is None:
            raise TransferError("NOT_FOUND", "Morph is not admitted")
        await manager.recall_from_frame({"schema": HABITAT_SCHEMA, "morph_id": morph_id,
                                         "source_frame": morph.get("source_frame")})

    async def handle_code_haven_admit(call: Any) -> None:
        await hass.data[DATA_KEY].handle_habitat("code-haven-admit", {
            "schema": FOUNDATION_REFLEX_SCHEMA, "event_id": call.context.id or str(uuid.uuid4()),
            "morph_id": call.data["morph_id"], "reason": call.data.get("reason", "OPERATOR_DIAGNOSTIC"),
        })

    async def handle_code_haven_discharge(call: Any) -> None:
        manager = hass.data[DATA_KEY]
        morph_id = str(call.data["morph_id"])
        admission = next((operation_id for operation_id, operation in reversed(list(manager.ledger.data["operations"].items()))
            if operation.get("operation_kind") == "CODE_HAVEN_ADMISSION"
            and operation.get("morph_id") == morph_id and operation.get("state") == "ADMITTED"), None)
        if admission is None:
            raise TransferError("ADMISSION_RECEIPT_REQUIRED", "no open Code Haven admission exists")
        await manager.handle_habitat("code-haven-discharge", {
            "schema": FOUNDATION_REFLEX_SCHEMA, "event_id": call.context.id or str(uuid.uuid4()),
            "morph_id": morph_id, "admission_id": admission, "target_place": call.data.get("target_place", "HORIZON"),
        })

    async def handle_nursery_pair(call: Any) -> None:
        await hass.data[DATA_KEY].handle_habitat("nursery-pair-admit", {
            "schema": FOUNDATION_REFLEX_SCHEMA, "event_id": call.context.id or str(uuid.uuid4()),
            "first_morph_id": call.data["first_morph_id"], "second_morph_id": call.data["second_morph_id"],
        })

    async def handle_transfer_recovery(call: Any) -> None:
        await hass.data[DATA_KEY].handle_habitat("recover-transfers", {
            "schema": FOUNDATION_REFLEX_SCHEMA, "event_id": call.context.id or str(uuid.uuid4()),
        })

    async def handle_void_enter(call: Any) -> None:
        await hass.data[DATA_KEY].handle_habitat("void-enter", {
            "schema": FOUNDATION_REFLEX_SCHEMA, "event_id": call.context.id or str(uuid.uuid4()),
            "morph_id": call.data["morph_id"],
        })

    async def handle_void_withdraw(call: Any) -> None:
        manager = hass.data[DATA_KEY]
        morph_id = str(call.data["morph_id"])
        stasis_id = next((operation_id for operation_id, operation in reversed(list(manager.ledger.data["operations"].items()))
            if operation.get("operation_kind") == "VOID_STASIS" and operation.get("morph_id") == morph_id
            and operation.get("state") == "STASIS"), None)
        if stasis_id is None:
            raise TransferError("STASIS_RECEIPT_REQUIRED", "no active Void stasis receipt exists")
        await manager.handle_habitat("void-withdraw", {
            "schema": FOUNDATION_REFLEX_SCHEMA, "event_id": call.context.id or str(uuid.uuid4()),
            "morph_id": morph_id, "stasis_id": stasis_id, "target_place": call.data.get("target_place", "HORIZON"),
        })

    async def handle_battle_spar(call: Any) -> None:
        await hass.data[DATA_KEY].handle_habitat("battle-spar", {
            "schema": "serein.morph-battle.v1", "battle_id": call.context.id or str(uuid.uuid4()),
            "first_morph_id": call.data["first_morph_id"], "second_morph_id": call.data["second_morph_id"],
            "mode": "UNRANKED_SPARRING",
        })

    hass.services.async_register(
        "morph_domain", "morph_place", handle_place,
        schema=vol.Schema({vol.Required("morph_id"): str,
                           vol.Required("place"): vol.In(sorted(PLACES))}),
    )
    hass.services.async_register(
        "morph_domain", "morph_care", handle_care,
        schema=vol.Schema({vol.Required("morph_id"): str,
                           vol.Required("action"): vol.In(sorted(CARE_ACTIONS))}),
    )
    async_register_admin_service(
        hass, "morph_domain", "return_to_birth_frame", handle_return_to_birth_frame,
        schema=vol.Schema({vol.Required("morph_id"): str}),
    )
    async_register_admin_service(
        hass, "morph_domain", "recall_to_horizon", handle_recall_to_horizon,
        schema=vol.Schema({vol.Required("morph_id"): str}),
    )
    hass.services.async_register(
        "morph_domain", "code_haven_admit", handle_code_haven_admit,
        schema=vol.Schema({vol.Required("morph_id"): str, vol.Optional("reason"): str}),
    )
    hass.services.async_register(
        "morph_domain", "code_haven_discharge", handle_code_haven_discharge,
        schema=vol.Schema({vol.Required("morph_id"): str,
                           vol.Optional("target_place", default="HORIZON"): vol.In(["HORIZON"])}),
    )
    hass.services.async_register(
        "morph_domain", "nursery_pair_admit", handle_nursery_pair,
        schema=vol.Schema({vol.Required("first_morph_id"): str, vol.Required("second_morph_id"): str}),
    )
    hass.services.async_register(
        "morph_domain", "recover_transfers", handle_transfer_recovery,
        schema=vol.Schema({}),
    )
    hass.services.async_register(
        "morph_domain", "void_enter", handle_void_enter,
        schema=vol.Schema({vol.Required("morph_id"): str}),
    )
    hass.services.async_register(
        "morph_domain", "void_withdraw", handle_void_withdraw,
        schema=vol.Schema({vol.Required("morph_id"): str,
                           vol.Optional("target_place", default="HORIZON"): vol.In(["HORIZON", "CODE_HAVEN"])}),
    )
    hass.services.async_register(
        "morph_domain", "battle_spar", handle_battle_spar,
        schema=vol.Schema({vol.Required("first_morph_id"): str, vol.Required("second_morph_id"): str}),
    )
    runtime = {
        "cancel": None,
        "last_started_at": None,
        "last_succeeded_at": None,
        "last_error": None,
    }
    hass.data[HABITAT_DATA_KEY] = runtime

    async def async_tick_habitats(_: Any) -> None:
        """Run one fault-contained engine tick and retain an API witness."""
        runtime["last_started_at"] = datetime.now(UTC).isoformat()
        try:
            await hass.data[DATA_KEY].tick_habitats()
        except Exception as err:  # Home Assistant must schedule the next tick.
            runtime["last_error"] = f"{type(err).__name__}: {err}"
            _LOGGER.exception("MorphDomain habitat tick failed; the next interval remains scheduled")
            return
        runtime["last_succeeded_at"] = datetime.now(UTC).isoformat()
        runtime["last_error"] = None

    # Catch up immediately after a reload/restart, then continue every 30 s.
    # This prevents a reload boundary from leaving every Morph frozen until an
    # unrelated mutation happens to advance the ledger.
    await async_tick_habitats(None)
    runtime["cancel"] = async_track_time_interval(
        hass,
        async_tick_habitats,
        TICK_INTERVAL,
    )

