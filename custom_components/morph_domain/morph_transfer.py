"""Home Assistant transport and durable-storage adapter for MorphDomain."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import uuid
from time import perf_counter
from typing import Any
from aiohttp import web

import voluptuous as vol
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers.storage import Store

from ._vendor.morph_sdk.transfer import *
from ._vendor.morph_sdk.transfer import _exact
from .http_policy import action_is_read, admin_authorized, durable_write_required
from .runtime_metrics import MorphRuntimeMetrics
from .morph_native_write import write_prepared_native_snapshot
from .morph_native_recall import read_frozen_frame_snapshot, validate_frame_successor
from .frame_owner_projection import project_frame_owner
from .morph_window_sern import emit_native_window,write_native_window
from .frame_native_admin_guard import FrameNativeAdminGuard, GUARD_DATA_KEY
from .frame_provider_lifetime import owned_frame_operation,require_provider_current

# Kept explicit for migration auditing and package-contract readback.
STORE_KEY = "morph_domain.transfer"
LEGACY_STORE_KEY = "serein_gateway.morph_transfer"

FRAME_CONTRACTS = {}  # Native config-entry options; no installation defaults.


def require_complete_frame_transport(hass, contract, *, returning):
    """Do not freeze or request a return through the installed legacy reflex."""
    keys=["native_read_service","freeze_service","native_state_service"]
    if returning:keys.extend(["request_service","prepare_import_service","fragment_import_service","import_service","resume_service","owner_refresh_service","owner_ingest_service","owner_read_service","owner_revoke_service"])
    if any(not contract.get(key) or not hass.services.has_service("esphome",contract[key]) for key in keys):
        raise TransferError("FRAME_NATIVE_UPGRADE_REQUIRED","complete canonical SERN native actions are not registered; no device action issued")
    if hass.services.supports_response("esphome",contract["native_read_service"])!=SupportsResponse.ONLY:
        raise TransferError("FRAME_NATIVE_UPGRADE_REQUIRED","whole-state native read response contract differs; no device action issued")
    for key in (["native_state_service","owner_read_service","owner_refresh_service"] if returning else ["native_state_service"]):
        if hass.services.supports_response("esphome",contract[key])!=SupportsResponse.ONLY:
            raise TransferError("FRAME_NATIVE_UPGRADE_REQUIRED","exact native response contract differs; no device action issued")
    guard=hass.data.get(GUARD_DATA_KEY)
    if not isinstance(guard,FrameNativeAdminGuard) or guard.hass is not hass or any(not guard.protected(contract[key]) for key in keys):
        raise TransferError("FRAME_OWNER_BOUNDARY_UNAVAILABLE","native Frame admin boundary is not current; no device action issued")


def canonical_window_service(hass,service):
    """Exact protected native argument contract; never invoke legacy Window."""
    guard=hass.data.get(GUARD_DATA_KEY)
    if not isinstance(guard,FrameNativeAdminGuard) or guard.hass is not hass or not guard.protected(service):
        return None
    entry=hass.services.async_services_for_domain("esphome").get(service)
    schema=getattr(getattr(entry,"schema",None),"schema",None)
    if type(schema) is not dict:return None
    names={key.schema if isinstance(key,vol.Marker) else key for key in schema}
    return entry if names=={"whole_digest","data"} else None


def build_frame_recall_offer(morph: dict[str, Any], transfer_id: str,
                             snapshot: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Use the exact full frozen snapshot, never a scalar reconstruction."""
    snapshot=deepcopy(snapshot)
    validate_frame_successor(morph["snapshot"],snapshot,founder_id=morph["founder_id"],engine_version=morph["engine_version"])
    created=now.astimezone(UTC)
    return {"schema":API_SCHEMA,"transfer_id":transfer_id,"morph_id":morph["morph_id"],
            "founder_id":morph["founder_id"],"device_birth_lineage":morph["device_birth_lineage"],
            "source_frame":morph["source_frame"],"target_frame":"HAOS",
            "generation":int(morph["generation"])+1,"predecessor_generation":int(morph["generation"]),
            "created_at":created.isoformat(),"expires_at":(created+timedelta(minutes=5)).isoformat(),
            "engine_version":morph["engine_version"],"genome":morph["genome"],
            "genome_sha256":morph["genome_sha256"],"snapshot":snapshot}

def reflex_notice_content(notice: dict[str, str]) -> tuple[str, str]:
    """Fail closed on unknown reflex kinds instead of sending a false diagnosis."""
    kind = notice["kind"]
    morph_id = notice["morph_id"]
    if kind == "HATCHED":
        return "Morph hatched", f"{morph_id} hatched and received a name in Nursery."
    if kind == "GRADUATED":
        return "Morph graduated", f"{morph_id} moved from Nursery to Horizon."
    if kind == "INTERVENTION":
        return "Morph needs Code Haven review", f"{morph_id} is isolated in Code Haven for Operator review."
    raise ValueError(f"unknown Morph reflex notice kind: {kind}")


class MorphTransferView(HomeAssistantView):
    url = "/api/morph-domain/v1/transfer/{action}"
    name = "api:morph-domain:v1:transfer"
    requires_auth = True

    async def post(self, request: Any, action: str) -> Any:
        if not admin_authorized("transfer", action, request.get("hass_user")):
            return self.json({"ok": False, "error": {"code": "ADMIN_REQUIRED", "message": "administrator authority is required"}}, status_code=403)
        manager: MorphTransferManager = request.app["hass"].data[DATA_KEY]
        try:
            body = await request.json()
            result = await manager.handle(action, body)
            if action in {"current-sern", "current-owner-sern"}:
                if type(result) is not bytes:
                    raise TransferError("INVALID_SERN_RESULT", "whole SERN bytes required")
                return web.Response(body=result, content_type="application/json", headers={"Cache-Control": "no-store"})
            response = self.json({"ok": True, "result": result})
            if action == "current-sern-page":
                response.headers["Cache-Control"] = "no-store"
            return response
        except TransferError as err:
            return self.json({"ok": False, "error": {"code": err.code, "message": str(err)}}, status_code=409)
        except (json.JSONDecodeError, vol.Invalid, TypeError, ValueError):
            return self.json({"ok": False, "error": {"code": "INVALID_REQUEST", "message": "request is invalid"}}, status_code=400)


class MorphTransferStatusView(HomeAssistantView):
    """Authenticated status read without transfer maintenance or storage writes."""

    url = "/api/morph-domain/v1/transfer/status/{transfer_id}"
    name = "api:morph-domain:v1:transfer:status:get"
    requires_auth = True

    async def get(self, request: Any, transfer_id: str) -> Any:
        manager: MorphTransferManager = request.app["hass"].data[DATA_KEY]
        try:
            result = await manager.handle("status", {"transfer_id": transfer_id})
            return self.json({"ok": True, "result": result})
        except TransferError as err:
            return self.json({"ok": False, "error": {"code": err.code, "message": str(err)}}, status_code=409)


class MorphTransferManager:
    def __init__(self, hass: HomeAssistant, ledger: MorphTransferLedger) -> None:
        from ._vendor.morph_engine.haos_runtime import build_haos_runtime
        self.hass = hass
        self.frame_provider_current=lambda:False
        self.store = Store[dict[str, Any]](hass, STORE_VERSION, STORE_KEY, private=True, atomic_writes=True)
        self.ledger = ledger
        self.lock = asyncio.Lock()
        self.metrics = MorphRuntimeMetrics()
        self.domain_runtime = build_haos_runtime(store_loaded=True, ledger_data=ledger.data)

    @owned_frame_operation
    async def handle(self, action: str, body: dict[str, Any]) -> dict[str, Any] | bytes:
        started = perf_counter()
        from .migration import legacy_engine_enabled
        if action not in {"status", "evidence"} and legacy_engine_enabled(self.hass):
            raise TransferError("ENGINE_CONFLICT", "legacy Morph engine is active")
        if action == "current-sern-page":
            _exact(body, {"morph_id", "first_part", "packet_sha256"}, "current SERN native page request")
            from .morph_native_pages import export_manager_current_page
            result = await export_manager_current_page(self, body["morph_id"], body["first_part"], body["packet_sha256"])
            self.metrics.record_storage_decision(performed=False)
            self.metrics.record_api(started, read=True)
            return result
        if action == "current-sern":
            _exact(body, {"morph_id"}, "current whole SERN request")
            from .morph_manager_export import export_manager_current_morph
            exported = await export_manager_current_morph(self, body["morph_id"])
            self.metrics.record_storage_decision(performed=False)
            self.metrics.record_api(started, read=True)
            return exported.state.packet.raw
        if action == "current-owner-sern":
            # Observe the actual durable owner and an explicitly selected saved
            # return operation. No reconciliation, persistence or grant issuance.
            if set(body) not in ({"morph_id"}, {"morph_id", "return_id", "committed"}):
                raise TransferError("INVALID_SCHEMA", "exact existing owner selection required")
            if not isinstance(body["morph_id"],str) or not body["morph_id"]:
                raise TransferError("INVALID_SCHEMA", "existing Morph identity required")
            if "return_id" in body and (not isinstance(body["return_id"],str) or not body["return_id"] or type(body["committed"]) is not bool):
                raise TransferError("INVALID_SCHEMA", "exact saved return selection required")
            from .frame_existing_owner_state import observe_existing_owner,emit_existing_owner_state
            async with self.lock:
                require_provider_current(self)
                selected=observe_existing_owner(self,body["morph_id"],return_id=body.get("return_id"),committed=body.get("committed",False))
                exported=emit_existing_owner_state(selected)
                self.metrics.record_storage_decision(performed=False)
                self.metrics.record_api(started,read=True)
                return exported.raw
        async with self.lock:
            require_provider_current(self)
            now = datetime.now(UTC)
            candidate = MorphTransferLedger(deepcopy(self.ledger.data))
            # Reads observe the last durable state; only the scheduler or a
            # mutation may reconcile expirations and persist a successor.
            maintenance_changed = False if action_is_read("transfer", action) else candidate.reconcile_expired(now)
            self.metrics.record_expiry_reconciliation(changed=maintenance_changed)
            if action == "prepare": result = candidate.prepare_inbound(body, now)
            elif action == "migrate": result = candidate.migrate_to_morph_core(body, now)
            elif action == "align-nine-core": result = candidate.align_existing_nine_core(body, now)
            elif action == "inward-bloom": result = candidate.record_inward_bloom(body, now)
            elif action == "repair-element": result = candidate.repair_primitive_element(body, now)
            elif action == "commit":
                _exact(body, {"transfer_id", "snapshot_digest"}, "commit request")
                result = candidate.commit_inbound(str(body["transfer_id"]), str(body["snapshot_digest"]), now)
            elif action == "status":
                if set(body) not in ({"transfer_id"}, {"return_id"}, {"lease_id"},
                                     {"transfer_id", "include_snapshot"}, {"return_id", "include_snapshot"},
                                     {"lease_id", "include_snapshot"}):
                    raise TransferError("INVALID_SCHEMA", "status request fields are not exact")
                result = candidate.status(str(body.get("transfer_id") or body.get("return_id") or body.get("lease_id")), include_snapshot=bool(body.get("include_snapshot")))
            elif action == "current-snapshot":
                _exact(body, {"morph_id"}, "current snapshot request")
                result = candidate.current_snapshot(str(body["morph_id"]))
            elif action == "evidence":
                _exact(body, {"operation_id"}, "evidence request")
                result = candidate.evidence_bundle(str(body["operation_id"]))
            elif action == "prepare-return": result = candidate.prepare_return(body, now)
            elif action == "commit-return":
                _exact(body, {"return_id", "snapshot_digest"}, "return commit request")
                result = candidate.commit_return(str(body["return_id"]), str(body["snapshot_digest"]), now)
            elif action == "prepare-host-lease":
                result = candidate.prepare_host_lease(body, now)
            elif action == "commit-host-lease":
                _exact(body, {"lease_id", "snapshot_digest", "render_digest", "destination_receipt"}, "host lease commit request")
                result = candidate.commit_host_lease(str(body["lease_id"]), str(body["snapshot_digest"]),
                                                     str(body["render_digest"]), body["destination_receipt"], now)
            elif action == "record-host-render":
                result = candidate.record_host_render(body, now)
            elif action == "revoke-host-lease":
                _exact(body, {"lease_id"}, "host lease revocation request")
                result = candidate.revoke_host_lease(str(body["lease_id"]), now)
            elif action == "prepare-host-return":
                result = candidate.prepare_host_return(body, now)
            elif action == "commit-host-return":
                _exact(body, {"transfer_id", "snapshot_digest"}, "host return commit request")
                result = candidate.commit_host_return(str(body["transfer_id"]),
                                                      str(body["snapshot_digest"]), now)
            else: raise TransferError("NOT_FOUND", "unknown transfer action")
            write_required = durable_write_required("transfer", action, maintenance_changed)
            if write_required:
                require_provider_current(self)
                await self.store.async_save(candidate.data)
                require_provider_current(self)
                self.ledger = candidate
            self.metrics.record_storage_decision(performed=write_required)
            self.metrics.record_api(started, read=action_is_read("transfer", action))
            return result

    @owned_frame_operation
    async def handle_habitat(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        started = perf_counter()
        """Mutate/read habitat state under the same durable authority lock."""
        from .migration import legacy_engine_enabled
        if action not in {"list", "status", "history", "starter-status", "chronicle-page", "battle-preview", "battle-history"} and legacy_engine_enabled(self.hass):
            raise TransferError("ENGINE_CONFLICT", "legacy Morph engine is active")
        from .morph_habitat import (
            advance_morph,
            care_for_morph,
            habitat_history,
            habitat_list,
            habitat_status,
            place_morph,
            read_environment,
            update_presentation,
            register_founder_axis,
            advance_founder_axis,
        )
        from ._vendor.morph_sdk.gen1_origin import create_starter, hatch_starter, starter_status

        async with self.lock:
            require_provider_current(self)
            now = datetime.now(UTC)
            candidate = MorphTransferLedger(deepcopy(self.ledger.data))
            # A habitat read must not advance time, expire an operation, or
            # save any Morph state. The scheduler owns elapsed-life work.
            changed = False if action_is_read("habitat", action) or action == "recover-transfers" else candidate.reconcile_expired(now)
            self.metrics.record_expiry_reconciliation(changed=changed)
            # The periodic scheduler is the only owner of elapsed-life advancement.
            # Reading the dashboard/API must never advance life or sample HAOS.
            if not action_is_read("habitat", action):
                if action not in {"game-start", "game-move", "reduce-event"}:
                    environment = read_environment(self.hass, now)
                    for morph in candidate.data["morphs"].values():
                        changed = advance_morph(morph, now, environment) or changed
            if action == "list":
                _exact(body, set(), "list request")
                result = habitat_list(candidate, now)
            elif action == "starter-status":
                _exact(body, set(), "starter status request")
                result = starter_status(candidate)
            elif action == "starter-create":
                result = create_starter(candidate, body, now)
                changed = True
            elif action == "starter-hatch":
                result = hatch_starter(candidate, body, now)
                changed = True
            elif action == "egg-hatch":
                from .morph_habitat import hatch_egg
                result = hatch_egg(candidate, body, now)
                changed = True
            elif action == "status":
                _exact(body, {"morph_id"}, "habitat status request")
                result = habitat_status(candidate, str(body["morph_id"]), now)
            elif action == "window":
                _exact(body, {"morph_id"}, "Morph Window request")
                morph_id=str(body["morph_id"])
                status=habitat_status(candidate,morph_id,now)
                selected=candidate.current_snapshot(morph_id)
                state=emit_native_window(selected["snapshot"],status,candidate.data["operations"],now,
                    current_source=lambda:self.lock.locked() and candidate.current_snapshot(morph_id)==selected)
                result=json.loads(state.raw)
            elif action == "place":
                result = place_morph(candidate, body, now)
                changed = True
            elif action == "care":
                result = care_for_morph(candidate, body, now)
                changed = True
            elif action == "environment-interaction":
                from .morph_habitat import apply_environment_interaction
                _exact(body, {"schema", "event_id", "morph_id", "activity"}, "environment interaction request")
                if body["schema"] != "serein.morph-foundation-reflex.v1":
                    raise TransferError("INVALID_SCHEMA", "environment reflex schema is not admitted")
                result = apply_environment_interaction(candidate, morph_id=str(body["morph_id"]),
                    event_id=str(body["event_id"]), activity=str(body["activity"]), now=now)
                changed = True
            elif action == "code-haven-admit":
                from .morph_habitat import admit_code_haven
                result = admit_code_haven(candidate, body, now)
                changed = True
            elif action == "code-haven-discharge":
                from .morph_habitat import discharge_code_haven
                result = discharge_code_haven(candidate, body, now)
                changed = True
            elif action == "nursery-pair-admit":
                from .morph_habitat import admit_nursery_pair
                result = admit_nursery_pair(candidate, body, now)
                changed = True
            elif action == "void-enter":
                from .morph_habitat import enter_void_stasis
                result = enter_void_stasis(candidate, body, now)
                changed = True
            elif action == "void-withdraw":
                from .morph_habitat import withdraw_void_stasis
                result = withdraw_void_stasis(candidate, body, now)
                changed = True
            elif action == "recover-transfers":
                _exact(body, {"schema", "event_id"}, "transfer recovery request")
                if body["schema"] != "serein.morph-foundation-reflex.v1":
                    raise TransferError("INVALID_SCHEMA", "recovery schema is not admitted")
                before = {key: value.get("state") for key, value in candidate.data["operations"].items()}
                recovered = candidate.reconcile_expired(now)
                after = {key: value.get("state") for key, value in candidate.data["operations"].items()}
                changed_ids = sorted(key for key in after if before.get(key) != after.get(key))
                result = {"schema": "serein.morph-foundation-reflex.v1", "reflex": "TRANSFER_RECOVERY",
                    "event_id": body["event_id"], "changed": recovered, "operation_ids": changed_ids,
                    "state": "RECONCILED" if recovered else "NO_PENDING_RECOVERY"}
                changed = recovered or changed
            elif action == "game-start":
                from .morph_habitat import start_garden_game
                result = start_garden_game(candidate, body, now)
                changed = True
            elif action == "game-move":
                from .morph_habitat import play_garden_game
                result = play_garden_game(candidate, body, now)
                changed = True
            elif action == "reduce-event":
                from ._vendor.morph_engine.event_reducer import reduce_local_event
                from ._vendor.morph_engine.haos_runtime import build_haos_runtime
                _exact(body, {"event", "sern_packet"}, "reducer request")
                domain_runtime = getattr(self, "domain_runtime", None)
                if domain_runtime is None:
                    domain_runtime = build_haos_runtime(store_loaded=True, ledger_data=self.ledger.data)
                result = reduce_local_event(candidate, body["event"], body["sern_packet"], now,
                                            domain_runtime=domain_runtime)
                # The one existing private Store must durably retain committed
                # and rejected tickets before either is acknowledged.
                changed = candidate.data != self.ledger.data
            elif action == "return-frame":
                # The complete frame return is an async, multi-boundary reflex;
                # it owns its lock and durable checkpoints below.
                raise TransferError("INTERNAL_ROUTE", "return-frame must use the transaction reflex")
            elif action == "call":
                # Retained only so old clients fail truthfully. A call receipt is
                # not a custody transfer and must never be exposed as one again.
                raise TransferError("CALL_ONLY_DISABLED", "use the complete return-frame reflex")
            elif action == "correct-event":
                from .morph_habitat import correct_habitat_event
                result = correct_habitat_event(candidate, body, now)
                changed = True
            elif action == "presentation":
                result = update_presentation(candidate, body, now)
                changed = True
            elif action == "register-axis":
                result = register_founder_axis(candidate, body, now)
                changed = True
            elif action == "advance-axis":
                result = advance_founder_axis(candidate, body, now)
                changed = True
            elif action == "history":
                _exact(body, {"morph_id"}, "history request")
                result = habitat_history(candidate, str(body["morph_id"]), now)
            elif action == "chronicle-page":
                from .morph_habitat import chronicle_page
                _exact(body, {"morph_id", "after_sequence", "limit"}, "chronicle page request")
                result = chronicle_page(candidate, str(body["morph_id"]), body["after_sequence"], body["limit"], now)
            elif action == "battle-preview":
                from ._vendor.morph_engine.battle import preview
                _exact(body, {"battle_id", "first_morph_id", "second_morph_id"}, "battle preview request")
                result = preview(candidate, str(body["first_morph_id"]), str(body["second_morph_id"]), str(body["battle_id"]))
            elif action == "battle-history":
                from ._vendor.morph_engine.battle import history
                _exact(body, set(), "battle history request")
                result = history(candidate)
            elif action == "battle-spar":
                from ._vendor.morph_engine.battle import resolve
                result = resolve(candidate, body, now)
                changed = True
            else:
                raise TransferError("NOT_FOUND", "unknown habitat action")
            if changed:
                require_provider_current(self)
                await self.store.async_save(candidate.data)
                require_provider_current(self)
                self.ledger = candidate
            self.metrics.record_storage_decision(performed=changed)
            self.metrics.record_api(started, read=action_is_read("habitat", action))
            return result

    @owned_frame_operation
    async def return_to_frame(self, body: dict[str, Any]) -> dict[str, Any]:
        """Run the destination-owned ESPHome return protocol as one resumable reflex."""
        _exact(body, {"schema", "morph_id", "target_frame"}, "frame return request")
        if body["schema"] != "serein.morph-habitat.v1":
            raise TransferError("INVALID_SCHEMA", "frame return schema is not admitted")
        morph_id = str(body["morph_id"])
        target_frame = str(body["target_frame"])
        contract = FRAME_CONTRACTS.get(target_frame)
        if contract is None:
            raise TransferError("FRAME_REFLEX_UNPROVEN", "this frame has no admitted full-return contract")

        require_complete_frame_transport(self.hass,contract,returning=True)
        async with self.lock:
            require_provider_current(self)
            now = datetime.now(UTC)
            candidate = MorphTransferLedger(deepcopy(self.ledger.data))
            candidate.reconcile_expired(now)
            morph = candidate.data["morphs"].get(morph_id)
            if morph is None:
                raise TransferError("NOT_FOUND", "Morph is not admitted")
            if morph.get("source_frame") != target_frame:
                raise TransferError("WRONG_LINEAGE", "return target is not the retained birth frame")
            habitat = morph.get("habitat") or {}
            if morph.get("authority") == "HAOS" and habitat.get("place") != "HORIZON":
                raise TransferError("RETURN_REQUIRES_HORIZON", "only a HAOS-owned Morph in Horizon may return")

            from .frame_native_return_state import read_native_return_state,require_native_phase
            native_state=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
            frame_state=native_state['phase']
            if frame_state in ('RECONCILE_REQUIRED','IMPORT_UNCERTAIN','RESUME_UNCERTAIN'):
                # Recover only the destination's original saved operation. This
                # never creates a replacement ID or treats uncertainty as expiry.
                saved_id=native_state['return_id']
                saved=candidate.status(saved_id,include_snapshot=True) if saved_id else None
                if (not native_state['frozen'] or saved is None or
                    saved.get('morph_id')!=morph_id or saved.get('target_frame')!=target_frame or
                    saved.get('operation_state') not in ('RETURN_PREPARED','RETURNED_ANDROID')):
                    raise TransferError('RETURN_JOURNAL_CONFLICT','uncertain destination needs its exact saved return operation')
                from .frame_owner_delivery import refresh_existing_owner_under_lock
                await refresh_existing_owner_under_lock(self,morph_id=morph_id,frame=target_frame,return_id=saved_id)
                native_state=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
                frame_state=native_state['phase']
                if native_state['return_id']!=saved_id:
                    raise TransferError('RETURN_JOURNAL_CONFLICT','original return selection changed during recovery')
            if ((frame_state=="FRAME_ACTIVE" and (native_state['frozen'] or native_state['generation']!=morph['generation'])) or
                (frame_state!="FRAME_ACTIVE" and (not native_state['frozen'] or native_state['generation']+1!=morph['generation']))):
                raise TransferError("GENERATION_CONFLICT","native frozen or active generation differs from the retained owner")
            if frame_state=="FROZEN_FOR_HAOS":
                if morph.get("authority") != "HAOS":
                    raise TransferError("AUTHORITY_CONFLICT", "frame and HAOS authority states disagree")
                # The destination creates and durably saves the return ID before
                # HAOS freezes its own authority. No HAOS-generated substitute exists.
                await self.hass.services.async_call(
                    "esphome", contract["request_service"], {}, blocking=True,
                )
                native_state=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
                frame_state=require_native_phase(native_state,"RETURN_REQUESTED")
            if frame_state not in ("RETURN_REQUESTED", "IMPORTED_INACTIVE", "FRAME_ACTIVE"):
                raise TransferError("FRAME_NOT_READY", "destination frame has no resumable return state")
            if ((frame_state=="FRAME_ACTIVE" and (native_state['frozen'] or native_state['generation']!=morph['generation'])) or
                (frame_state!="FRAME_ACTIVE" and (not native_state['frozen'] or native_state['generation']+1!=morph['generation']))):
                raise TransferError("GENERATION_CONFLICT","actual destination tuple changed")
            return_id=native_state['return_id']
            if not return_id:
                raise TransferError("DESTINATION_ID_NOT_DURABLE", "frame did not publish its saved return id")

            operation = candidate.data.get("operations", {}).get(return_id)
            if operation is None:
                if frame_state != "RETURN_REQUESTED":
                    raise TransferError("RETURN_JOURNAL_MISSING","imported or active destination has no retained HAOS return journal; reconciliation required")
                if morph.get("authority") != "HAOS":
                    raise TransferError("RETURN_JOURNAL_MISSING", "destination request has no HAOS recovery journal")
                expires_at = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
                prepared = candidate.prepare_return({
                    "schema": API_SCHEMA,
                    "return_id": return_id,
                    "morph_id": morph_id,
                    "target_frame": target_frame,
                    "expires_at": expires_at,
                }, datetime.now(UTC))
                require_provider_current(self)
                await self.store.async_save(candidate.data)
                require_provider_current(self)
                self.ledger = candidate
            else:
                prepared = candidate.status(return_id, include_snapshot=True)
                if prepared.get("morph_id") != morph_id or operation.get("target_frame") != target_frame:
                    raise TransferError("RETURN_JOURNAL_CONFLICT", "saved return journal targets another Morph or frame")

            # SDK owner/checkpoint SHA and native payload SHA are distinct.
            # Retain the SDK digest for commit/current-owner proof; send the
            # exact payload digest selected by the native prepare operation.
            if validate_snapshot(prepared["snapshot"])!=prepared["snapshot_digest"]:
                raise TransferError("RETURN_JOURNAL_CONFLICT","prepared SDK checkpoint digest changed")
            native_payload_digest=prepared["snapshot"]["sha256"]
            if type(native_payload_digest) is not str or len(native_payload_digest)!=64:
                raise TransferError("RETURN_JOURNAL_CONFLICT","native payload digest required")
            service_data={"return_id":return_id,"snapshot_digest":native_payload_digest,"generation":prepared["generation"]}
            from .frame_owner_delivery import refresh_existing_owner_under_lock
            if frame_state!="FRAME_ACTIVE":
                await refresh_existing_owner_under_lock(self,morph_id=morph_id,frame=target_frame,return_id=return_id)
            if frame_state=="RETURN_REQUESTED":
                selected_snapshot=deepcopy(prepared["snapshot"])
                selected_owner=project_frame_owner(self,morph_id,target_frame,return_id=return_id)
                def current_prepared():
                    return selected_owner.current()
                async def prepare_native(metadata):
                    await self.hass.services.async_call("esphome",contract["prepare_import_service"],metadata,blocking=True)
                async def fragment_native(fragments):
                    await self.hass.services.async_call("esphome",contract["fragment_import_service"],{"fragments":fragments},blocking=True)
                await write_prepared_native_snapshot(selected_snapshot,return_id=return_id,generation=prepared["generation"],
                    call_prepare=prepare_native,call_fragment=fragment_native,current_source=current_prepared)
                if not current_prepared():raise TransferError("RETURN_JOURNAL_CONFLICT","selected prepared return changed")
                await self.hass.services.async_call("esphome",contract["import_service"],service_data,blocking=True)
                native_state=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
                frame_state=require_native_phase(native_state,"IMPORTED_INACTIVE")
                if not native_state['frozen'] or native_state['generation']+1!=prepared['generation'] or native_state['return_id']!=return_id:
                    raise TransferError("RETURN_JOURNAL_CONFLICT","native imported original tuple differs")

            if operation is None or operation.get("state") == "RETURN_PREPARED":
                committed_candidate = MorphTransferLedger(deepcopy(candidate.data))
                committed = committed_candidate.commit_return(return_id, prepared["snapshot_digest"], datetime.now(UTC))
                require_provider_current(self)
                await self.store.async_save(committed_candidate.data)
                require_provider_current(self)
                self.ledger = committed_candidate
            else:
                committed = candidate.status(return_id)
            committed_owner=project_frame_owner(self,morph_id,target_frame,return_id=return_id,committed=True)
            if frame_state!="FRAME_ACTIVE":
                await refresh_existing_owner_under_lock(self,morph_id=morph_id,frame=target_frame,return_id=return_id)
            if frame_state!="FRAME_ACTIVE":
                await self.hass.services.async_call(
                    "esphome", contract["resume_service"],
                    {"return_id": return_id, "snapshot_digest": native_payload_digest},
                    blocking=True,
                )
                if not committed_owner.current():
                    raise TransferError("RETURN_JOURNAL_CONFLICT","committed owner changed during native resume")
                native_state=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
                frame_state=require_native_phase(native_state,"FRAME_ACTIVE")
                if native_state['frozen'] or native_state['generation']!=prepared['generation'] or native_state['return_id']!=return_id:
                    raise TransferError("RETURN_JOURNAL_CONFLICT","native resumed original tuple differs")
            if not committed_owner.current():
                raise TransferError("RETURN_JOURNAL_CONFLICT","committed owner changed before result")
            return {
                "schema": "serein.morph-frame-return-result.v1",
                "return_id": return_id,
                "morph_id": morph_id,
                "target_frame": target_frame,
                "snapshot_digest": prepared["snapshot_digest"],
                "generation": prepared["generation"],
                "custody_committed": committed["authority"] == target_frame,
                "destination_state_durable": True,
                "destination_render_verified": False,
                "frame_state": frame_state,
                "operation_state": committed["operation_state"],
            }

    @owned_frame_operation
    async def recall_from_frame(self, body: dict[str, Any]) -> dict[str, Any]:
        """Freeze an admitted birth frame and atomically reclaim its Morph into Horizon."""
        _exact(body, {"schema", "morph_id", "source_frame"}, "frame recall request")
        if body["schema"] != "serein.morph-habitat.v1":
            raise TransferError("INVALID_SCHEMA", "frame recall schema is not admitted")
        morph_id, source_frame = str(body["morph_id"]), str(body["source_frame"])
        contract = FRAME_CONTRACTS.get(source_frame)
        if contract is None:
            raise TransferError("FRAME_REFLEX_UNPROVEN", "this frame has no admitted full-recall contract")
        require_complete_frame_transport(self.hass,contract,returning=False)
        async with self.lock:
            require_provider_current(self)
            now = datetime.now(UTC)
            candidate = MorphTransferLedger(deepcopy(self.ledger.data))
            candidate.reconcile_expired(now)
            morph = candidate.data["morphs"].get(morph_id)
            if morph is None:
                raise TransferError("NOT_FOUND", "Morph is not admitted")
            if morph.get("source_frame") != source_frame:
                raise TransferError("WRONG_LINEAGE", "recall source is not the retained birth frame")
            if morph.get("authority") != source_frame:
                raise TransferError("AUTHORITY_CONFLICT", "birth frame does not own the current generation")
            from .frame_native_return_state import read_native_return_state,require_native_phase
            state=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
            if state['phase']!="FRAME_ACTIVE" or state['frozen'] or state['generation']!=morph['generation']:
                raise TransferError("FRAME_NOT_READY", "frame generation or authority does not match HAOS")
            guard=self.hass.data.get(GUARD_DATA_KEY)
            registrations={key:self.hass.services.async_services_for_domain('esphome').get(contract[key]) for key in ('native_read_service','native_state_service','freeze_service')}
            def native_current():return isinstance(guard,FrameNativeAdminGuard) and guard.hass is self.hass and all(guard.protected(contract[key]) and self.hass.services.async_services_for_domain('esphome').get(contract[key]) is value for key,value in registrations.items())
            if not native_current():raise TransferError("FRAME_OWNER_BOUNDARY_UNAVAILABLE","exact native source changed")
            transfer_id = f"frame-{int(morph['generation']) + 1}-{uuid.uuid4().hex}"
            await self.hass.services.async_call("esphome", contract["freeze_service"],
                                                {"transfer_id": transfer_id}, blocking=True)
            frozen=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
            require_native_phase(frozen,"FROZEN_FOR_HAOS")
            if not frozen['frozen'] or frozen['generation']!=morph['generation'] or not native_current():
                raise TransferError("GENERATION_CONFLICT", "frame froze a different generation")
            selected=deepcopy(morph)
            def current_frozen():
                actual=self.ledger.data["morphs"].get(morph_id)
                # Each native full-checkpoint page independently verifies the
                # same frozen phase and this exact transfer ID on the Frame.
                return actual==selected and native_current()
            async def page(part,digest):
                return await self.hass.services.async_call("esphome",contract["native_read_service"],
                    {"first_part":part,"expected_digest":digest,"transfer_id":transfer_id},
                    blocking=True,return_response=True)
            snapshot=await read_frozen_frame_snapshot(page,lambda:int(asyncio.get_running_loop().time()*1000),
                previous_snapshot=selected["snapshot"],founder_id=selected["founder_id"],
                engine_version=selected["engine_version"],current_source=current_frozen)
            if not current_frozen():raise TransferError("FRAME_SOURCE_CHANGED","frozen owner selection changed")
            frozen=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
            if frozen['phase']!="FROZEN_FOR_HAOS" or not frozen['frozen'] or frozen['generation']!=selected['generation'] or not current_frozen():
                raise TransferError("FRAME_SOURCE_CHANGED","actual native source changed after full snapshot read")
            offer=build_frame_recall_offer(selected,transfer_id,snapshot,datetime.now(UTC))
            prepared = candidate.prepare_inbound(offer, datetime.now(UTC))
            require_provider_current(self)
            await self.store.async_save(candidate.data)
            require_provider_current(self)
            self.ledger = candidate
            # PREPARED is the published durable boundary. Commit/place on a
            # detached ledger so a failed final save cannot advance live RAM.
            committed_candidate = MorphTransferLedger(deepcopy(candidate.data))
            active = committed_candidate.commit_inbound(transfer_id, prepared["snapshot_digest"], datetime.now(UTC))
            from ._vendor.morph_engine.habitat import place_morph
            placed = place_morph(committed_candidate, {"schema": "serein.morph-habitat.v1",
                                             "event_id": f"horizon-{transfer_id}",
                                             "morph_id": morph_id, "place": "HORIZON"}, datetime.now(UTC))
            require_provider_current(self)
            await self.store.async_save(committed_candidate.data)
            require_provider_current(self)
            self.ledger = committed_candidate
            return {"schema": "serein.morph-frame-recall-result.v1", "transfer_id": transfer_id,
                    "morph_id": morph_id, "source_frame": source_frame,
                    "snapshot_digest": active["snapshot_digest"], "generation": active["generation"],
                    "custody_committed": active["authority"] == "HAOS",
                    "source_state_durable": frozen['phase']=="FROZEN_FOR_HAOS" and frozen['frozen'],
                    "destination_state_durable": True, "destination_render_verified": False,
                    "place": placed["place"], "operation_state": active["operation_state"]}

    @owned_frame_operation
    async def tick_habitats(self) -> None:
        """Persist one bounded interval for every HAOS-owned active Morph."""
        from .migration import legacy_engine_enabled
        if legacy_engine_enabled(self.hass):
            return
        from .morph_habitat import (
            advance_morph,
            habitat_status,
            read_environment,
            run_automatic_reflexes,
            run_social_reflexes,
        )
        started = perf_counter()
        frame_windows = []
        async with self.lock:
            require_provider_current(self)
            now = datetime.now(UTC)
            candidate = MorphTransferLedger(deepcopy(self.ledger.data))
            changed = candidate.reconcile_expired(now)
            self.metrics.record_expiry_reconciliation(changed=changed)
            environment = read_environment(self.hass, now)
            evaluated = 0
            advanced = 0
            for morph in candidate.data["morphs"].values():
                evaluated += 1
                morph_advanced = advance_morph(morph, now, environment)
                advanced += int(morph_advanced)
                changed = morph_advanced or changed
            reflex_changed, notices = run_automatic_reflexes(candidate, now)
            changed = reflex_changed or changed
            social_changed = run_social_reflexes(candidate, now)
            changed = social_changed or changed
            if changed:
                require_provider_current(self)
                await self.store.async_save(candidate.data)
                require_provider_current(self)
                self.ledger = candidate
            # Capture a complete SERN source under the actual owner lock.
            # Delivery remains below custody/life and uses no alternate packet.
            for morph_id,morph in candidate.data["morphs"].items():
                contract=FRAME_CONTRACTS.get(str(morph.get("source_frame")))
                if not contract or not contract.get("window_service"):continue
                service=str(contract["window_service"])
                if canonical_window_service(self.hass,service) is None:continue
                status=habitat_status(candidate,morph_id,now)
                selected=candidate.current_snapshot(morph_id)
                state=emit_native_window(selected["snapshot"],status,candidate.data["operations"],now,
                    current_source=lambda:self.lock.locked() and candidate.current_snapshot(morph_id)==selected)
                frame_windows.append((service,state,morph_id,deepcopy(morph),deepcopy(candidate.data["operations"])))
            self.metrics.record_storage_decision(performed=changed)
            self.metrics.record_tick(started, evaluated=evaluated, advanced=advanced)
            for notice in notices:
                title, message = reflex_notice_content(notice)
                await self.hass.services.async_call(
                    "persistent_notification", "create",
                    {"notification_id": notice["id"], "title": title, "message": message},
                    blocking=False,
                )
        for service,state,morph_id,source_morph,source_operations in frame_windows:
            selected_service=canonical_window_service(self.hass,service)
            if selected_service is None:continue
            async def current_window():
                async with self.lock:
                    require_provider_current(self)
                    return (canonical_window_service(self.hass,service) is selected_service and
                            self.ledger.data["morphs"].get(morph_id)==source_morph and
                            self.ledger.data["operations"]==source_operations)
            async def deliver_fragment(payload):
                require_provider_current(self)
                await self.hass.services.async_call("esphome",service,payload,blocking=True)
            try:
                # Window and its private-read owner must select the SAME actual
                # checkpoint. Background HAOS care may change its body each
                # tick; an old cached owner cannot authorize a newer Window.
                from .frame_native_return_state import read_native_return_state
                from .frame_owner_delivery import refresh_existing_owner_under_lock
                contract=FRAME_CONTRACTS[source_morph['source_frame']]
                async with self.lock:
                    require_provider_current(self)
                    if self.ledger.data['morphs'].get(morph_id)!=source_morph or self.ledger.data['operations']!=source_operations:continue
                    observed=await read_native_return_state(self.hass,contract,provider_current=self.frame_provider_current)
                    pending=observed['return_id'] if observed['frozen'] and observed['phase'] in ('RETURN_REQUESTED','IMPORTED_INACTIVE','RESUME_COMMITTED','RECONCILE_REQUIRED','IMPORT_UNCERTAIN','RESUME_UNCERTAIN') else ''
                    await refresh_existing_owner_under_lock(self,morph_id=morph_id,frame=source_morph['source_frame'],return_id=pending)
                await write_native_window(state,call_fragment=deliver_fragment,current_source=current_window)
            except Exception:
                # Source withdrawal or a sleeping Frame never changes custody
                # or rolls back life. A later tick creates its own fresh state.
                continue


async def async_setup_morph_transfer(hass: HomeAssistant) -> None:
    from .frame_native_admin_guard import ensure_frame_native_admin_guard
    from .frame_owner_services import register_frame_owner_services
    ensure_frame_native_admin_guard(hass)
    if DATA_KEY in hass.data:
        if not isinstance(hass.data[DATA_KEY],MorphTransferManager) or hass.data[DATA_KEY].hass is not hass:
            raise RuntimeError('actual Morph provider manager ownership conflict')
        register_frame_owner_services(hass,hass.data[DATA_KEY])
        return
    store = Store[dict[str, Any]](hass, STORE_VERSION, STORE_KEY, private=True, atomic_writes=True)
    data = await store.async_load()
    if data is None:
        legacy_store = Store[dict[str, Any]](
            hass, STORE_VERSION, LEGACY_STORE_KEY, private=True, atomic_writes=True
        )
        legacy_data = await legacy_store.async_load()
        if legacy_data is not None:
            # Copy, never move: the old integration remains a rollback source.
            data = deepcopy(legacy_data)
            await store.async_save(data)
    ledger = MorphTransferLedger(data or MorphTransferLedger.empty().data)
    identity_created = False
    if not ledger.data.get("installation_id"):
        ledger.data["installation_id"] = uuid.uuid4().hex
        identity_created = True
    if ledger.reconcile_expired(datetime.now(UTC)):
        await store.async_save(ledger.data)
    elif identity_created:
        await store.async_save(ledger.data)
    manager = MorphTransferManager(hass, ledger)
    manager.store = store
    hass.data[DATA_KEY] = manager
    try:register_frame_owner_services(hass,manager)
    except Exception:
        if hass.data.get(DATA_KEY) is manager:hass.data.pop(DATA_KEY,None)
        raise
    hass.http.register_view(MorphTransferView)
    hass.http.register_view(MorphTransferStatusView)
