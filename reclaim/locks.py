"""固定口径下开浇时锁定的回流水份额。

每笔锁定指向一个回收号；同一回收号可被多张混用单分次锁定，累计锁定不
超过登记量。单停止后未用的锁定不再占用可用回流水，行保留作证据。
"""
SCHEMA = '''
CREATE TABLE IF NOT EXISTS reclaim_locks (
    round_id TEXT NOT NULL,
    run TEXT NOT NULL,
    reclaim_op TEXT NOT NULL,
    liters INTEGER NOT NULL,
    PRIMARY KEY (round_id, run, reclaim_op)
);
'''


def add_locks(connection, round_id, run, locked):
    connection.executemany('INSERT INTO reclaim_locks VALUES (?, ?, ?, ?)',
                           [(round_id, run, item['reclaim_op'], item['liters']) for item in locked])


def list_run_locks(connection, round_id, run):
    rows = connection.execute('''SELECT reclaim_op, liters FROM reclaim_locks
                                 WHERE round_id = ? AND run = ? ORDER BY reclaim_op''', (round_id, run))
    return [{'reclaim_op': row['reclaim_op'], 'liters': row['liters']} for row in rows]
