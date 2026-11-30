"""回流水账本与台站余额口径。

新水口径保持原核算：净入账减实际出水（全部按新水等价扣账）减在浇单余下
的物理承诺，即为普通开浇和退拨可动用的新水 `available`。回流水另行登记：
已登记量减去混用单实耗量，再减去固定口径下在浇单仍锁住的未用份额，得到
`reclaimed_available`。
"""
from reclaim.locks import list_run_locks
from reclaim.registration import list_reclaims
from rounds.storage import decode
from watering.history import list_run_events
from watering.runs import list_active_runs, list_runs


def iter_reclaim_uses(connection, round_id, run=None):
    rows = connection.execute('SELECT event FROM meter_events WHERE round_id = ? ORDER BY run, position',
                              (round_id,))
    for row in rows:
        event = decode(row['event'])
        if run is not None and event['run'] != run:
            continue
        for use in event.get('reclaim_uses', []):
            yield event['run'], use


def summarize_reclaims(connection, round_id):
    """返回登记量、各号实耗、各号在浇单仍锁定的未用份额及汇总余量。"""
    registered = {item['reclaim_op']: item['liters'] for item in list_reclaims(connection, round_id)}
    used = {op: 0 for op in registered}
    for _, use in iter_reclaim_uses(connection, round_id):
        used[use['reclaim_op']] = used.get(use['reclaim_op'], 0) + use['liters']
    active = list_active_runs(connection, round_id)
    locked = {op: 0 for op in registered}
    for run in active:
        locked_here = {item['reclaim_op']: item['liters']
                       for item in list_run_locks(connection, round_id, run.run)}
        consumed_here = {}
        for _, use in iter_reclaim_uses(connection, round_id, run.run):
            consumed_here[use['reclaim_op']] = consumed_here.get(use['reclaim_op'], 0) + use['liters']
        for op, amount in locked_here.items():
            locked[op] = locked.get(op, 0) + max(amount - consumed_here.get(op, 0), 0)
    return {'registered': registered, 'used': used, 'locked': locked}


def reclaimed_available_liters(connection, round_id):
    """已登记且未用、也未被在浇固定单锁住的回流水量。

    已实耗部分已不在登记余量内，只需再扣除在浇单锁定中尚未实耗的份额。
    """
    ledger_info = summarize_reclaims(connection, round_id)
    available = 0
    for op, liters in ledger_info['registered'].items():
        available += liters - ledger_info['used'].get(op, 0) - ledger_info['locked'].get(op, 0)
    return available


def has_reclaim_activity(connection, round_id):
    if list_reclaims(connection, round_id):
        return True
    return any(run.mixed for run in list_runs(connection, round_id))


def _fresh_commitment(connection, round_id, run):
    """在浇单仍需保证的新水承诺。"""
    events = list_run_events(connection, round_id, run.run)
    spent = sum(event['liters'] for event in events)
    remaining_limit = run.limit - spent
    if not run.mixed:
        return remaining_limit
    if run.policy == 'fixed':
        locked_total = sum(item['liters'] for item in list_run_locks(connection, round_id, run.run))
        reclaim_left = locked_total - sum(use['liters']
                                          for _, use in iter_reclaim_uses(connection, round_id, run.run))
        return remaining_limit - reclaim_left
    return remaining_limit


def summarize_fresh(connection, round_id):
    """返回物理实出总量与在浇单仍需保证的新水承诺。

    `dispensed` 仍是全部实际出水（普通单全为新水，混用单含两类水），
    与原口径一致；新水余额只按实际耗用的新水与新水承诺扣减。
    """
    dispensed = 0
    committed = 0
    for run in list_runs(connection, round_id):
        events = list_run_events(connection, round_id, run.run)
        dispensed += sum(event['liters'] for event in events)
        if run.stop_op is None:
            committed += _fresh_commitment(connection, round_id, run)
    return dispensed, committed


def fresh_debit(connection, round_id):
    """新水口径的实际占用：实耗新水加在浇新水承诺。"""
    return actual_fresh_used(connection, round_id) + sum(
        _fresh_commitment(connection, round_id, run) for run in list_active_runs(connection, round_id))


def actual_fresh_used(connection, round_id):
    return sum(event.get('fresh', event['liters']) for run in list_runs(connection, round_id)
               for event in list_run_events(connection, round_id, run.run))
