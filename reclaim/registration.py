"""回流水登记（台站 /reclaim）。

一次成功回收引用本站同班一张普通开浇单上的成功普通计量。每个原计量最多
被一个回收号登记。回收回执沿用全站的 operations 原件表，另在 reclaims
表中保存可核算的登记行，并对原计量号建唯一索引防止重复登记。
"""
from allocation.receipts import match_original_request, read_original_receipt, store_original_receipt
from rounds.capacity import parse_liters
from rounds.storage import ApiError, identifier
from watering.history import read_meter_operation

SCHEMA = '''
CREATE TABLE IF NOT EXISTS reclaims (
    round_id TEXT NOT NULL,
    reclaim_op TEXT NOT NULL,
    meter_op TEXT NOT NULL,
    liters INTEGER NOT NULL,
    PRIMARY KEY (round_id, reclaim_op),
    UNIQUE (round_id, meter_op)
);
'''


def read_reclaim_receipt(connection, round_id, op):
    return read_original_receipt(connection, 'reclaim', round_id, op)


def _row_for_meter(connection, round_id, meter_op):
    return connection.execute('SELECT * FROM reclaims WHERE round_id = ? AND meter_op = ?',
                              (round_id, meter_op)).fetchone()


def list_reclaims(connection, round_id):
    rows = connection.execute('SELECT * FROM reclaims WHERE round_id = ? ORDER BY reclaim_op', (round_id,))
    return [dict(row) for row in rows]


def reclaim_water(connection, request, writable):
    round_id = request['round']
    op, meter_op = identifier(request['op']), identifier(request['meter_op'])
    liters = parse_liters(request['liters'])
    previous = match_original_request(read_reclaim_receipt(connection, round_id, op), request)
    if previous is not None:
        return previous
    writable()
    meter = read_meter_operation(connection, round_id, meter_op)
    if meter is None:
        raise ApiError(404, 'meter_not_found')
    meter_result = meter[1]
    duplicate = _row_for_meter(connection, round_id, meter_op)
    if duplicate is not None:
        raise ApiError(409, 'original_request_conflict')
    if meter_result.get('status') != 'dispensed' or 'fresh' in meter_result:
        raise ApiError(400, 'invalid_reclaim_source')
    if liters > meter_result['liters']:
        raise ApiError(400, 'invalid_liters')
    connection.execute('INSERT INTO reclaims (round_id, reclaim_op, meter_op, liters) VALUES (?, ?, ?, ?)',
                       (round_id, op, meter_op, liters))
    result = {**request, 'status': 'reclaimed'}
    return store_original_receipt(connection, 'reclaim', request, result)
