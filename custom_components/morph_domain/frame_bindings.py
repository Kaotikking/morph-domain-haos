"""Validated installation-owned native Frame options; no embedded device routes."""
from copy import deepcopy
import re

SERVICE_SUFFIXES = {
    "window_service": "morph_window_update",
    "request_service": "morph_transfer_request_return",
    "prepare_import_service": "morph_transfer_prepare_import",
    "fragment_import_service": "morph_transfer_import_fragment",
    "import_service": "morph_transfer_import_return",
    "resume_service": "morph_transfer_resume",
    "freeze_service": "morph_transfer_freeze",
    "native_read_service": "sern_morph_read",
    "native_state_service": "sern_read",
    "owner_refresh_service": "sern_owner_refresh",
    "owner_ingest_service": "sern_owner_ingest",
    "owner_read_service": "sern_owner_read",
    "owner_revoke_service": "sern_owner_revoke",
}
META_FIELDS = {"native_participant", "state_native_name", "request_native_name"}


def validate_frame_bindings(value):
    """Validate the whole mapping before changing any active reference."""
    if type(value) is not dict:
        raise ValueError("binding object required")
    if not value:
        return {"frame_contracts": {}, "owner_targets": {}}
    if set(value) != {"frame_contracts", "owner_targets"}:
        raise ValueError("exact binding fields required")
    contracts, owners = value["frame_contracts"], value["owner_targets"]
    if type(contracts) is not dict or type(owners) is not dict or len(contracts) > 64 or set(contracts) != set(owners):
        raise ValueError("exact paired Frame mappings required")
    prefixes = set()
    for frame, contract in contracts.items():
        prefix = owners[frame]
        if type(frame) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,127}", frame):
            raise ValueError("bounded Frame identity required")
        if type(prefix) is not str or not re.fullmatch(r"[a-z0-9_]{1,80}", prefix) or prefix in prefixes:
            raise ValueError("unique exact native prefix required")
        prefixes.add(prefix)
        if type(contract) is not dict or set(contract) != set(SERVICE_SUFFIXES) | META_FIELDS:
            raise ValueError("complete native contract required")
        for key, suffix in SERVICE_SUFFIXES.items():
            if type(contract[key]) is not str or contract[key] != prefix + "_" + suffix:
                raise ValueError("native service does not match owner prefix")
        for key in META_FIELDS:
            text = contract[key]
            if type(text) is not str or not 1 <= len(text) <= 160 or any(ord(c) < 32 or ord(c) == 127 for c in text):
                raise ValueError("bounded native metadata required")
    return deepcopy(value)


def apply_frame_bindings(value):
    """Called only during config-entry setup; no I/O or native invocation."""
    selected = validate_frame_bindings(value)
    from .morph_transfer import FRAME_CONTRACTS
    from .frame_owner_delivery import OWNER_TARGETS
    from . import frame_native_admin_guard
    FRAME_CONTRACTS.clear()
    FRAME_CONTRACTS.update(selected["frame_contracts"])
    OWNER_TARGETS.clear()
    OWNER_TARGETS.update(selected["owner_targets"])
    frame_native_admin_guard.NATIVE_FRAME_PREFIXES.clear()
    frame_native_admin_guard.NATIVE_FRAME_PREFIXES.update(selected["owner_targets"].values())
    return deepcopy(selected)
