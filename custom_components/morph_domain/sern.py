"""One complete canonical SERN participant state, never an alternate envelope.

Native API event/ticket/operation records remain native owner controls. They
are not placed in a second SERN projection or allowed to replace Morph state.
"""
from __future__ import annotations
import json
from typing import Any
from .complete_state import StateError, parse_complete_state
from .morph_state import CompleteMorphState

class SernStateError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

def validate_sern_state(value: bytes | dict[str, Any]) -> CompleteMorphState:
    """Read exact bytes, or losslessly validate an already-parsed native object.

    For dict input the digest identifies canonical serialization, not original
    HTTP bytes. Parsing/digest/schema validation grant no source/custody rights.
    """
    try:
        if type(value) is bytes:
            raw = value
        elif type(value) is dict:
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8", errors="strict")
        else:
            raise StateError("canonical_state_bytes_or_object_required")
        result = CompleteMorphState(parse_complete_state(raw))
        native = result.sdk_state()
        if type(value) is dict and native != {"schema": "serein.morph-nine-core.v1", **value}:
            raise StateError("lossy_native_object_serialization")
        return result
    except (TypeError, ValueError, RecursionError, UnicodeError) as error:
        raise SernStateError("INVALID_SERN_STATE", "complete canonical Morph state required") from error
