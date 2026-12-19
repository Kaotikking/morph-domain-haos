"""Native owner observations from the actual serialized Morph ledger.

These are local adapter objects, never another SERN packet, a Card, a storage
grant or a replacement for the authenticated provider/admin boundary.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC,datetime
from typing import Any

from ._vendor.morph_sdk.transfer import MorphTransferLedger,TransferError,validate_snapshot

@dataclass(frozen=True)
class FrameOwnerProjection:
    manager:Any
    morph_id:str
    frame:str
    checkpoint:dict
    operation:dict|None=None
    operation_id:str|None=None
    committed:bool=False

    def current(self):
        try:
            provider=getattr(self.manager,"frame_provider_current",None)
            if provider is not None and (not callable(provider) or not provider()):return False
            if not self.manager.lock.locked() or not isinstance(self.manager.ledger,MorphTransferLedger):return False
            actual=self.manager.ledger.current_snapshot(self.morph_id)
            if actual!=self.checkpoint or actual['source_frame']!=self.frame:return False
            if self.operation is None:return not self.committed and actual['authority']==self.frame
            op=self.manager.ledger.status(self.operation_id,include_snapshot=True)
            if op!=self.operation or op.get('target_frame')!=self.frame:return False
            if self.committed:
                phase=(op['operation_state']=='RETURNED_ANDROID' and actual['authority']==self.frame and
                       op['morph_state']=='REMOTE_ACTIVE')
            else:
                if datetime.fromisoformat(op['expires_at'].replace('Z','+00:00'))<=datetime.now(UTC):return False
                phase=op['operation_state']=='RETURN_PREPARED' and actual['authority']=='FROZEN_FOR_RETURN'
            return (phase and
                    op['morph_id']==self.morph_id and op['generation']==actual['generation'] and
                    op['snapshot_digest']==actual['snapshot_digest'] and op['snapshot']==actual['snapshot'])
        except (TransferError,KeyError,ValueError,TypeError,AttributeError):return False

def project_frame_owner(manager,morph_id,frame,*,return_id=None,committed=False):
    """Called inside the existing admin operation and manager lock only.

    No I/O, persistence or permission issuance. The native bridge must preserve
    this source selection and apply its separate authenticated handoff policy.
    """
    if not manager.lock.locked() or not isinstance(manager.ledger,MorphTransferLedger):
        raise TransferError('OWNER_SELECTION_REQUIRED','actual serialized Morph owner required')
    current=deepcopy(manager.ledger.current_snapshot(morph_id));validate_snapshot(current['snapshot'])
    operation=deepcopy(manager.ledger.status(return_id,include_snapshot=True)) if return_id else None
    if type(committed) is not bool or (committed and not return_id):
        raise TransferError('OWNER_SELECTION_REQUIRED','exact committed return operation required')
    selected=FrameOwnerProjection(manager,morph_id,frame,current,operation,return_id,committed)
    if not selected.current():raise TransferError('OWNER_SELECTION_CHANGED','Frame owner checkpoint or prepared return is not current')
    return selected
