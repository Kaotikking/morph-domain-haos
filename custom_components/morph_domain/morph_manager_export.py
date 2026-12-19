"""Read-only whole-SERN export from the existing Morph manager's real ledger.

The caller stays behind the existing admin/provider boundary. This module
registers no route and grants no publication, transfer, host or action authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .complete_state import StateError
from .morph_snapshot_state import emit_complete_morph_snapshot
from .morph_state import CompleteMorphState
from ._vendor.morph_sdk.transfer import MorphTransferLedger


@dataclass(frozen=True)
class CurrentMorphExport:
    """Native binding metadata; only state.packet.raw is a SERN wire object."""
    state: CompleteMorphState
    morph_id: str
    host_generation: int
    snapshot_digest: str
    owner_read_receipt_digest: str


async def export_manager_current_morph(manager: Any, morph_id: str) -> CurrentMorphExport:
    """Use the actual durable checkpoint and existing manager serialization.

    No maintenance reconciliation, store save, lease, life tick or transport
    runs here. Host generation stays out of the Morph lineage generation. The
    result is a source observation, not permission to publish its private data.
    """
    if type(morph_id) is not str or not morph_id:
        raise StateError("exact_morph_selection_required")
    async with manager.lock:
        if not isinstance(manager.ledger, MorphTransferLedger):
            raise StateError("native_morph_ledger_required")
        selected = manager.ledger.current_snapshot(morph_id)
        if selected["morph_id"] != morph_id:
            raise StateError("requested_ledger_identity_conflict")
        generation = selected["generation"]
        if type(generation) is not int or generation < 0:
            raise StateError("invalid_host_generation")
        core = selected["snapshot"]["payload"]["morph_core"]
        state = emit_complete_morph_snapshot(selected["snapshot"])
        identity = state.sdk_state()["root"]["identity"]
        if (identity["morph_id"] != morph_id
                or identity["device_birth_lineage"] != selected["device_birth_lineage"]):
            raise StateError("ledger_core_identity_conflict")
        # Defensive current-record check also catches mutation that bypassed
        # the existing lock. It does not create a new revision or trust clock.
        current = manager.ledger.current_snapshot(morph_id)
        if current["receipt_digest"] != selected["receipt_digest"]:
            raise StateError("current_morph_selection_changed")
        return CurrentMorphExport(
            state=state,
            morph_id=morph_id,
            host_generation=generation,
            snapshot_digest=selected["snapshot_digest"],
            owner_read_receipt_digest=selected["receipt_digest"],
        )
