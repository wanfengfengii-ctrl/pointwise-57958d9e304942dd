"""混用单开浇（/begin 带 reuse=true）与两类水合计核定。"""
from allocation.receipts import match_original_request, read_original_receipt, store_original_receipt
from outlet.balances import read_allowance
from outlet.queue import mark_order_started, read_order
from reclaim import ledger
from reclaim.locks import add_locks
from reclaim.policy import ACTIVE_POLICY
from rounds.storage import identifier
from watering.runs import create_run, list_active_runs


def _active_mixed_run(connection, round_id):
    return any(run.mixed for run in list_active_runs(connection, round_id))


def _fixed_locks(connection, round_id, limit):
    """按回收号顺序锁定至多 limit 升当时可用回流水。"""
    summary = ledger.summarize_reclaims(connection, round_id)
    locked = []
    remaining = limit
    for op in sorted(summary['registered']):
        if remaining == 0:
            break
        available = (summary['registered'][op] - summary['used'].get(op, 0)
                     - summary['locked'].get(op, 0))
        take = min(remaining, max(available, 0))
        if take:
            locked.append({'reclaim_op': op, 'liters': take})
            remaining -= take
    return locked


def begin_mixed_order(connection, request, writable):
    round_id = request['round']
    op, order_id = identifier(request['op']), identifier(request['order'])
    previous = match_original_request(read_original_receipt(connection, 'begin', round_id, op), request)
    if previous is not None:
        return previous
    writable()
    order = read_order(connection, round_id, order_id)
    fresh_available = read_allowance(connection, round_id)['available']
    reclaim_available = ledger.reclaimed_available_liters(connection, round_id)
    if order['run'] is not None:
        result = {**request, 'status': 'denied', 'reason': 'order_started'}
    elif _active_mixed_run(connection, round_id):
        result = {**request, 'status': 'denied', 'reason': 'mixed_run_active',
                  'available': fresh_available, 'reclaimed_available': reclaim_available}
    else:
        locked = _fixed_locks(connection, round_id, order['limit']) if ACTIVE_POLICY == 'fixed' else []
        fresh_required = order['limit'] - sum(item['liters'] for item in locked)
        if fresh_required > fresh_available:
            result = {**request, 'status': 'denied', 'reason': 'insufficient_allowance',
                      'available': fresh_available, 'reclaimed_available': reclaim_available}
        else:
            run = create_run(connection, round_id, request['station'], order, op,
                             mixed=True, policy=ACTIVE_POLICY)
            if locked:
                add_locks(connection, round_id, run.run, locked)
            mark_order_started(connection, round_id, order_id, run.run)
            result = {**request, 'status': 'opened', 'run': run.run, 'limit': run.limit,
                      'policy': ACTIVE_POLICY, 'available': fresh_available - fresh_required,
                      'reclaimed_available': reclaim_available - sum(item['liters'] for item in locked)}
    return store_original_receipt(connection, 'begin', request, result)
