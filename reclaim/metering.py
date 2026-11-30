"""混用单计量：把每笔实浇拆成新水与各回收号用量。"""
from allocation.receipts import match_original_request, store_original_receipt
from reclaim import ledger
from reclaim.locks import list_run_locks
from rounds.storage import identifier
from watering.history import (append_dispense_event, list_run_events, read_meter_operation,
                              sum_run_dispensed)
from watering.runs import read_run


def _fixed_split(connection, round_id, run_id, liters):
    used_by_op = {}
    for _, use in ledger.iter_reclaim_uses(connection, round_id, run_id):
        used_by_op[use['reclaim_op']] = used_by_op.get(use['reclaim_op'], 0) + use['liters']
    reclaim_uses = []
    remaining = liters
    for lock in list_run_locks(connection, round_id, run_id):
        if remaining == 0:
            break
        left = lock['liters'] - used_by_op.get(lock['reclaim_op'], 0)
        take = min(remaining, max(left, 0))
        if take:
            reclaim_uses.append({'reclaim_op': lock['reclaim_op'], 'liters': take})
            remaining -= take
    return reclaim_uses


def _per_meter_split(connection, round_id, liters):
    summary = ledger.summarize_reclaims(connection, round_id)
    reclaim_uses = []
    remaining = liters
    for op in sorted(summary['registered']):
        if remaining == 0:
            break
        available = (summary['registered'][op] - summary['used'].get(op, 0)
                     - summary['locked'].get(op, 0))
        take = min(remaining, max(available, 0))
        if take:
            reclaim_uses.append({'reclaim_op': op, 'liters': take})
            remaining -= take
    return reclaim_uses


def meter_mixed_run(connection, request, writable):
    round_id = request['round']
    op, run_id = identifier(request['op']), identifier(request['run'])
    liters = request['liters']
    previous = match_original_request(read_meter_operation(connection, round_id, op), request)
    if previous is not None:
        return previous
    writable()
    run = read_run(connection, round_id, run_id)
    events = list_run_events(connection, round_id, run_id)
    cumulative = sum_run_dispensed(events) + liters
    if run.stop_op is not None:
        result = {**request, 'status': 'denied', 'reason': 'run_stopped'}
    elif cumulative > run.limit:
        result = {**request, 'status': 'denied', 'reason': 'run_limit'}
    else:
        if run.policy == 'fixed':
            reclaim_uses = _fixed_split(connection, round_id, run_id, liters)
        else:
            reclaim_uses = _per_meter_split(connection, round_id, liters)
        reclaim_liters = sum(item['liters'] for item in reclaim_uses)
        result = {**request, 'status': 'dispensed', 'sequence': len(events) + 1,
                  'cumulative': cumulative, 'remaining': run.limit - cumulative,
                  'fresh': liters - reclaim_liters, 'reclaim_uses': reclaim_uses}
        append_dispense_event(connection, result)
    return store_original_receipt(connection, 'meter', request, result)
