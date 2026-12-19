"""Observe existing serialized owner/journal facts in the one complete SERN.

No new identity, issuer, grant, custody, policy or owner is created. The reserved
Root data is an observation of actual saved native records, not authorization
for a receiving Frame. Its native bootstrap must still check its real journal,
current source, private-read/storage decisions and selected physical profile.
"""
from __future__ import annotations
from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any
from .complete_state import CORES,StateError,parse_complete_state
from .morph_state import _plain
from .morph_snapshot_state import CompleteMorphSnapshot,emit_complete_morph_snapshot
from .frame_owner_projection import project_frame_owner
from ._vendor.morph_sdk.transfer import MorphTransferLedger,TransferError,validate_snapshot,sha256_json

OWNER_DATA='native_frame_owner'

def _host_generation(value):
    return type(value) is int and 0<=value<=2147483647

@dataclass(frozen=True)
class ExistingOwnerObservation:
    manager:Any
    checkpoint:dict
    operation:dict|None
    selected_operation:Any=None

    def current(self):
        try:
            provider=getattr(self.manager,'frame_provider_current',None)
            if provider is not None and (not callable(provider) or not provider()):return False
            if not self.manager.lock.locked() or not isinstance(self.manager.ledger,MorphTransferLedger):return False
            actual=self.manager.ledger.current_snapshot(self.checkpoint['morph_id'])
            if actual!=self.checkpoint:return False
            return self.selected_operation is None or self.selected_operation.current()
        except (TransferError,KeyError,ValueError,TypeError,AttributeError):return False

def observe_existing_owner(manager,morph_id,*,return_id=None,committed=False):
    if not manager.lock.locked() or not isinstance(manager.ledger,MorphTransferLedger):
        raise TransferError('OWNER_SELECTION_REQUIRED','actual serialized owner source required')
    if type(committed) is not bool or (committed and not return_id):
        raise TransferError('OWNER_SELECTION_REQUIRED','exact saved committed return operation required')
    checkpoint=deepcopy(manager.ledger.current_snapshot(morph_id))
    selected=None;operation=None
    if return_id is not None:
        selected=project_frame_owner(manager,morph_id,checkpoint['source_frame'],return_id=return_id,committed=committed)
        operation=deepcopy(selected.operation)
    result=ExistingOwnerObservation(manager,checkpoint,operation,selected)
    if not result.current():raise TransferError('OWNER_SELECTION_CHANGED','saved owner observation changed')
    return result

def select_existing_owner_for_read(manager,morph_id,frame,return_id=''):
    """Current SDK source; unselected journal remains UNKNOWN, never empty.

    An absent/terminal old request cannot suppress independent read-only owner
    data. It never supplies an active return, a generation or local life grant.
    """
    if not manager.lock.locked():raise TransferError('OWNER_SELECTION_REQUIRED','actual serialized SDK owner required')
    checkpoint=manager.ledger.current_snapshot(morph_id)
    if checkpoint['source_frame']!=frame:raise TransferError('WRONG_LINEAGE','existing source Frame differs')
    selected=return_id or None;committed=False
    if selected:
        try:operation=manager.ledger.status(selected,include_snapshot=True)
        except TransferError as error:
            if error.code!='NOT_FOUND' or checkpoint['authority']==frame:raise
            selected=None
        else:
            if operation.get('morph_id')!=morph_id or operation.get('target_frame')!=frame:
                raise TransferError('WRONG_LINEAGE','saved request belongs to another Morph or Frame')
            phase=operation['operation_state']
            if phase in ('RETURN_PREPARED','RETURNED_ANDROID'):
                committed=phase=='RETURNED_ANDROID'
                if committed and operation['generation']<checkpoint['generation']:selected=None;committed=False
            elif checkpoint['authority']!=frame:selected=None
            else:raise TransferError('OWNER_SELECTION_CHANGED','saved return is not a current prepared or committed operation')
    return observe_existing_owner(manager,morph_id,return_id=selected,committed=committed)

def emit_existing_owner_state(selected:ExistingOwnerObservation):
    if type(selected) is not ExistingOwnerObservation or not selected.current():
        raise TransferError('OWNER_SELECTION_REQUIRED','current actual owner observation required')
    checkpoint=deepcopy(selected.checkpoint);snapshot=checkpoint.pop('snapshot')
    if validate_snapshot(snapshot)!=checkpoint['snapshot_digest']:
        raise StateError('owner_checkpoint_digest_changed')
    complete=emit_complete_morph_snapshot(snapshot)
    values={name:_plain(complete.packet.cores[name]) for name in CORES}
    if OWNER_DATA in values['root']:raise StateError('reserved_native_owner_context_collision')
    operation=deepcopy(selected.operation)
    if operation is not None:
        original=operation.pop('snapshot',None)
        if original!=snapshot:raise StateError('owner_operation_snapshot_changed')
    # None means not selected/unknown; never an assertion that a journal is empty.
    values['root'][OWNER_DATA]={'checkpoint':checkpoint,'operation':operation,
        'operation_id':selected.selected_operation.operation_id if selected.selected_operation else None,
        'committed':selected.selected_operation.committed if selected.selected_operation else False}
    raw=json.dumps(values,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')
    result=parse_complete_state(raw)
    recovered,observed=read_existing_owner_state(result.raw)
    if recovered!=snapshot or observed['checkpoint']!=selected.checkpoint or not selected.current():
        raise StateError('owner_source_changed')
    return result

def read_existing_owner_state(raw:bytes):
    """Validate data consistency only; this does not prove recipient authority."""
    state=parse_complete_state(raw);values={name:_plain(state.cores[name]) for name in CORES}
    if type(values['root']) is not dict:raise StateError('native_owner_root_object_required')
    observed=values['root'].pop(OWNER_DATA,None)
    if type(observed) is not dict or set(observed)!={'checkpoint','operation','operation_id','committed'}:
        raise StateError('exact_existing_owner_observation_required')
    if type(observed['committed']) is not bool:raise StateError('exact_owner_commit_selection_required')
    source=json.dumps(values,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')
    snapshot=CompleteMorphSnapshot(parse_complete_state(source)).snapshot()
    checkpoint=deepcopy(observed['checkpoint'])
    if type(checkpoint) is not dict or 'snapshot' in checkpoint:raise StateError('owner_checkpoint_context_required')
    checkpoint['snapshot']=snapshot
    receipt=checkpoint.pop('receipt_digest',None)
    if (checkpoint.get('schema')!='serein.morph-current-snapshot.v1' or
            not _host_generation(checkpoint.get('generation')) or
            checkpoint.get('morph_id')!=snapshot['payload']['morph_core']['root']['identity']['morph_id'] or
            checkpoint.get('snapshot_digest')!=validate_snapshot(snapshot) or sha256_json(checkpoint)!=receipt):
        raise StateError('existing_owner_checkpoint_conflict')
    checkpoint['receipt_digest']=receipt
    operation=deepcopy(observed['operation']);operation_id=observed['operation_id']
    if operation is None:
        if operation_id is not None or observed['committed']:raise StateError('saved_operation_missing')
    else:
        if type(operation) is not dict or 'snapshot' in operation or not isinstance(operation_id,str) or not operation_id:
            raise StateError('exact_saved_operation_required')
        if (operation.get('return_id')!=operation_id or operation.get('morph_id')!=checkpoint['morph_id'] or
                not _host_generation(operation.get('generation')) or
                operation.get('target_frame')!=checkpoint['source_frame'] or operation.get('generation')!=checkpoint['generation'] or
                operation.get('snapshot_digest')!=checkpoint['snapshot_digest']):
            raise StateError('owner_operation_selection_conflict')
        required='RETURNED_ANDROID' if observed['committed'] else 'RETURN_PREPARED'
        if operation.get('operation_state')!=required:raise StateError('owner_operation_phase_conflict')
        operation['snapshot']=snapshot
        operation_receipt=operation.pop('receipt_digest',None)
        if sha256_json(operation)!=operation_receipt:raise StateError('owner_operation_receipt_conflict')
        operation['receipt_digest']=operation_receipt
    return snapshot,{'checkpoint':checkpoint,'operation':operation,'operation_id':operation_id,'committed':observed['committed']}

async def existing_owner_state_current(manager,raw:bytes):
    """Re-read the actual serialized checkpoint/selected journal without writes.

    Used by the existing authenticated provider integration, never as a
    transport-connected shortcut or recipient permission. Selected prepared
    operations are checked for expiry by the actual FrameOwnerProjection.
    """
    try:
        _,observed=read_existing_owner_state(raw)
        async with manager.lock:
            selected=observe_existing_owner(manager,observed['checkpoint']['morph_id'],
                return_id=observed['operation_id'],committed=observed['committed'])
            return emit_existing_owner_state(selected).raw==raw and selected.current()
    except (StateError,TransferError,KeyError,ValueError,TypeError,AttributeError):
        return False
