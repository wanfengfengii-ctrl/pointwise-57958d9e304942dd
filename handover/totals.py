from collections import Counter

from rounds.storage import encode


def tally_shift_water(definition, snapshots):
    actual = sum(event['liters'] for snapshot in snapshots for run in snapshot['runs'] for event in run['events'])
    return {'total': definition['total'], 'dispensed': actual, 'unused': definition['total'] - actual}


def is_reclaim_round(snapshots):
    return any(snapshot.get('reclaims') or any(run.get('mixed') for run in snapshot['runs'])
               for snapshot in snapshots)


def tally_reclaim_water(definition, snapshots):
    dispensed = sum(event['liters'] for snapshot in snapshots for run in snapshot['runs']
                    for event in run['events'])
    fresh = sum(event.get('fresh', event['liters']) for snapshot in snapshots for run in snapshot['runs']
                for event in run['events'])
    reclaimed = dispensed - fresh
    return {'total': definition['total'], 'dispensed': dispensed, 'fresh': fresh,
            'reclaimed': reclaimed, 'unused': definition['total'] - fresh}


def _facts(items):
    return Counter(encode(item) for item in items)


def _verify_runs(snapshot):
    for run in snapshot['runs']:
        events = run['events']
        stopped = run['stop']
        measured = sum(event['liters'] for event in events)
        if (stopped is None or stopped['status'] != 'stopped' or stopped['dispensed'] != measured
                or stopped['released'] != run['limit'] - measured or measured > run['limit']):
            return False
        if [event['sequence'] for event in events] != list(range(1, len(events) + 1)):
            return False
        for event in events:
            uses = event.get('reclaim_uses', [])
            ops = [use['reclaim_op'] for use in uses]
            if len(ops) != len(set(ops)):
                return False
            if any(type(use.get('liters')) is not int or use['liters'] <= 0 for use in uses):
                return False
            if run.get('mixed'):
                if type(event.get('fresh')) is not int or event['fresh'] < 0:
                    return False
                if sum(use['liters'] for use in uses) + event['fresh'] != event['liters']:
                    return False
            elif uses or 'fresh' in event:
                return False
    return True


def _verify_reclaim_evidence(snapshots):
    # 回收号按台、班归站，逐站核对登记原据与各笔混用实耗。
    for snapshot in snapshots:
        station = snapshot['station']
        registered = {}
        for receipt in snapshot.get('reclaims', []):
            if receipt.get('status') != 'reclaimed':
                return False
            if receipt['op'] in registered:
                return False
            registered[receipt['op']] = receipt
        used = Counter()
        for run in snapshot['runs']:
            for event in run['events']:
                for use in event.get('reclaim_uses', []):
                    if use['reclaim_op'] not in registered:
                        return False
                    used[use['reclaim_op']] += use['liters']
        for op, receipt in registered.items():
            if used[op] > receipt['liters']:
                return False
        for run in snapshot['runs']:
            for event in run['events']:
                # 只有混用单可以引用回收号；混用单本身可以一笔全用新水（空列表）。
                if event.get('reclaim_uses') and not run.get('mixed'):
                    return False
                if run.get('mixed') and type(event.get('fresh')) is not int:
                    return False
    return True


def verify_shift_totals(definition, snapshots, grants, transfers, totals):
    if [snapshot['station'] for snapshot in snapshots] != definition['stations']:
        return False
    if totals['unused'] < 0:
        return False
    completed_grants = [grant for grant in grants if grant['status'] == 'complete']
    completed_transfers = [transfer for transfer in transfers if transfer['status'] == 'complete']
    issued = sum(item['liters'] for item in completed_grants)
    if issued > definition['total']:
        return False
    for snapshot in snapshots:
        station = snapshot['station']
        expected_credits = [grant['delivery'] for grant in completed_grants if grant['station'] == station]
        expected_credits.extend(item['delivery'] for item in completed_transfers if item['target'] == station)
        expected_returns = [item['source_receipt'] for item in completed_transfers if item['source'] == station]
        if _facts(snapshot['credits']) != _facts(expected_credits) or _facts(snapshot['returns']) != _facts(expected_returns):
            return False
        if not _verify_runs(snapshot):
            return False
        consumed = sum(event['liters'] for run in snapshot['runs'] for event in run['events'])
        net = sum(item['credit']['liters'] for item in expected_credits) - sum(item['debited'] for item in expected_returns)
        if is_reclaim_round(snapshots):
            if not _verify_reclaim_evidence(snapshots):
                return False
            fresh_used = sum(event.get('fresh', event['liters']) for run in snapshot['runs']
                             for event in run['events'])
            balance = snapshot['allowance']
            expected_balance = {'net': net, 'dispensed': consumed, 'committed': 0,
                                'available': net - fresh_used}
            if 'policy' in balance:
                if balance['policy'] not in ('fixed', 'per_meter'):
                    return False
                # 封班时全部混用单已收水，登记回流水要么实耗要么仍留账，
                # 但不再有锁定/承诺占用；这里核对台账自洽而非回填原值。
                expected_balance['policy'] = balance['policy']
                expected_balance['reclaimed_available'] = (
                    sum(item['liters'] for item in snapshot.get('reclaims', []))
                    - sum(use['liters'] for run in snapshot['runs'] for event in run['events']
                          for use in event.get('reclaim_uses', [])))
            if balance != expected_balance:
                return False
        else:
            balance = snapshot['allowance']
            if balance != {'net': net, 'dispensed': consumed, 'committed': 0, 'available': net - consumed}:
                return False
        if balance['available'] < 0:
            return False
    available = sum(snapshot['allowance']['available'] for snapshot in snapshots)
    if is_reclaim_round(snapshots):
        fresh_total = sum(event.get('fresh', event['liters']) for snapshot in snapshots
                          for run in snapshot['runs'] for event in run['events'])
        return fresh_total + available == issued
    return totals['dispensed'] + available == issued


def verify_reclaim_shift(definition, snapshots, grants, transfers, totals):
    if [snapshot['station'] for snapshot in snapshots] != definition['stations']:
        return False
    policies = {run['policy'] for snapshot in snapshots for run in snapshot['runs'] if run.get('mixed')}
    if len(policies) > 1:
        return False
    snapshot_policies = {snapshot['allowance'].get('policy') for snapshot in snapshots
                         if 'policy' in snapshot['allowance']}
    if policies and snapshot_policies and snapshot_policies != policies:
        return False
    return verify_shift_totals(definition, snapshots, grants, transfers, totals)
