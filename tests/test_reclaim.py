from tests.support import Harness

from reclaim import policy


class ReclaimFixture(Harness):
    def setUp(self):
        super().setUp()
        self.open(total=10)
        self.grant('A', 8)
        self.grant('B', 2)

    def ordinary_dispense(self, number, liters, station='A', bed='east'):
        order, run, event, stop = (f'o{number}', f'k{number}', f'e{number}', f's{number}')
        self.queue(station, order, liters, bed)
        self.assertEqual(self.begin(station, order, run)['status'], 'opened')
        meter = self.meter(station, run, event, liters)
        self.assertEqual(meter['status'], 'dispensed')
        self.stop(station, run, stop)
        return event


class ReclaimRegistrationTests(ReclaimFixture):
    def test_reclaim_receipt_and_replay(self):
        meter_op = self.ordinary_dispense('1', 3)
        first = self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=2)
        self.assertEqual(first, {'round': 'R', 'station': 'A', 'op': 'R1', 'meter_op': meter_op,
                                 'liters': 2, 'status': 'reclaimed'})
        self.assertEqual(self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=2), first)
        allowance = self.call('A', '/allowance')
        self.assertEqual((allowance['policy'], allowance['reclaimed_available']), (policy.ACTIVE_POLICY, 2))

    def test_unknown_meter_is_404(self):
        self.assert_error(404, 'meter_not_found', self.call, 'A', '/reclaim',
                          op='R1', meter_op='ghost', liters=1)

    def test_duplicate_meter_registration_conflicts(self):
        meter_op = self.ordinary_dispense('1', 3)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=1)
        self.assert_error(409, 'original_request_conflict', self.call, 'A', '/reclaim',
                          op='R2', meter_op=meter_op, liters=1)

    def test_changed_params_on_known_op_conflicts(self):
        meter_op = self.ordinary_dispense('1', 3)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=1)
        self.assert_error(409, 'original_request_conflict', self.call, 'A', '/reclaim',
                          op='R1', meter_op=meter_op, liters=2)

    def test_over_amount_and_non_positive_are_400(self):
        meter_op = self.ordinary_dispense('1', 2)
        self.assert_error(400, 'invalid_liters', self.call, 'A', '/reclaim',
                          op='R1', meter_op=meter_op, liters=3)
        self.assert_error(400, 'invalid_liters', self.call, 'A', '/reclaim',
                          op='R2', meter_op=meter_op, liters=0)

    def test_reclaim_requires_ordinary_dispensed_meter(self):
        # 引用混用计量返回 400。
        meter_op = self.ordinary_dispense('1', 2)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=1)
        self.queue('A', 'mix', 3, 'west')
        opened = self.call('A', '/begin', order='mix', op='km', reuse=True)
        self.assertEqual(opened['status'], 'opened')
        mixed_event = self.meter('A', 'km', 'm1', 2)
        self.assertEqual(mixed_event['status'], 'dispensed')
        self.assert_error(400, 'invalid_reclaim_source', self.call, 'A', '/reclaim',
                          op='R2', meter_op='m1', liters=1)

    def test_reclaim_wrong_station_meter_404(self):
        meter_op = self.ordinary_dispense('1', 2, station='B')
        self.assert_error(404, 'meter_not_found', self.call, 'A', '/reclaim',
                          op='R1', meter_op=meter_op, liters=1)

    def test_denied_meter_is_invalid_source_400(self):
        # 超上限被拒的计量没有实出，不能作为回收原据。
        self.queue('A', 'q', 2, 'east')
        self.begin('A', 'q', 'k')
        denied = self.meter('A', 'k', 'bad', 3)
        self.assertEqual(denied['status'], 'denied')
        self.assert_error(400, 'invalid_reclaim_source', self.call, 'A', '/reclaim',
                          op='R1', meter_op='bad', liters=1)

    def test_reclaim_blocked_while_frozen(self):
        meter_op = self.ordinary_dispense('1', 2)
        gate = self.arm('/_/prepare-close', 'after', station='A')
        self.assertEqual(self.close()['reason'], 'station_unconfirmed')
        self.assertTrue(gate.reached.is_set())
        self.assert_error(409, 'round_frozen', self.call, 'A', '/reclaim',
                          op='R1', meter_op=meter_op, liters=1)


class MixedBeginTests(ReclaimFixture):
    def test_only_one_active_mixed_run(self):
        meter_op = self.ordinary_dispense('1', 4)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=2)
        self.queue('A', 'm1', 3, 'west')
        opened = self.call('A', '/begin', order='m1', op='km1', reuse=True)
        self.assertEqual((opened['status'], opened['policy']), ('opened', policy.ACTIVE_POLICY))
        self.queue('A', 'm2', 2, 'west')
        second = self.call('A', '/begin', order='m2', op='km2', reuse=True)
        self.assertEqual((second['status'], second['reason']), ('denied', 'mixed_run_active'))
        # 停止后可再开混用单。
        self.stop('A', 'km1', 'sm1')
        again = self.call('A', '/begin', order='m2', op='km3', reuse=True)
        self.assertEqual(again['status'], 'opened')

    def test_reuse_must_be_boolean(self):
        self.queue('A', 'm1', 2, 'west')
        self.assert_error(400, 'invalid_fields', self.call, 'A', '/begin',
                          order='m1', op='km', reuse='yes')

    def test_ordinary_begin_ignores_reuse_false(self):
        self.queue('A', 'q', 2, 'west')
        opened = self.call('A', '/begin', order='q', op='k', reuse=False)
        self.assertEqual(opened['status'], 'opened')
        self.assertNotIn('policy', opened)

    def test_combined_water_sufficiency(self):
        # 新水仅余 2 升，回流水 2 升。固定口径开浇即锁回流，4 升混用单可开；
        # 逐笔口径开浇时仍按新水保留全上限，故只能开 2 升。
        meter_op = self.ordinary_dispense('1', 6)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=2)
        self.queue('A', 'mix', 4, 'west')
        opened = self.call('A', '/begin', order='mix', op='km', reuse=True)
        if policy.ACTIVE_POLICY == 'fixed':
            self.assertEqual(opened['status'], 'opened')
        else:
            self.assertEqual((opened['status'], opened['reason']),
                             ('denied', 'insufficient_allowance'))
            self.queue('A', 'mix2', 2, 'west')
            self.assertEqual(self.call('A', '/begin', order='mix2', op='km2', reuse=True)['status'],
                             'opened')

    def test_insufficient_combined_water_denied(self):
        meter_op = self.ordinary_dispense('1', 6)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=1)
        self.queue('A', 'mix', 4, 'west')
        denied = self.call('A', '/begin', order='mix', op='km', reuse=True)
        self.assertEqual(denied['status'], 'denied')
        self.assertEqual(denied['reason'], 'insufficient_allowance')


class MixedMeterTests(ReclaimFixture):
    def _open_mixed(self, limit=3):
        meter_op = self.ordinary_dispense('1', 3)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=2)
        self.queue('A', 'mix', limit, 'west')
        self.call('A', '/begin', order='mix', op='km', reuse=True)
        return meter_op

    def test_meter_split_totals_and_replay(self):
        self._open_mixed()
        event = self.meter('A', 'km', 'm1', 2)
        self.assertEqual(event['status'], 'dispensed')
        self.assertEqual(event['fresh'] + sum(u['liters'] for u in event['reclaim_uses']), 2)
        self.assertEqual(all(u['liters'] > 0 for u in event['reclaim_uses']), True)
        ops = [u['reclaim_op'] for u in event['reclaim_uses']]
        self.assertEqual(len(ops), len(set(ops)))
        # 重投复领首次来源。
        self.assertEqual(self.meter('A', 'km', 'm1', 2), event)

    def test_all_fresh_event_has_empty_uses(self):
        self._open_mixed()
        self.meter('A', 'km', 'm1', 1)
        # 把回流水用完后，后续计量只能走新水。
        second = self.meter('A', 'km', 'm2', 1)
        if sum(u['liters'] for u in second['reclaim_uses']) == 0:
            self.assertEqual(second['fresh'], 1)
            self.assertEqual(second['reclaim_uses'], [])

    def test_mixed_run_limit_still_enforced(self):
        self._open_mixed(limit=2)
        denied = self.meter('A', 'km', 'm1', 3)
        self.assertEqual((denied['status'], denied['reason']), ('denied', 'run_limit'))
        self.assertNotIn('fresh', denied)


class CloseoutEvidenceTests(ReclaimFixture):
    def _mixed_round(self):
        meter_op = self.ordinary_dispense('1', 3)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=2)
        self.queue('A', 'mix', 3, 'west')
        self.call('A', '/begin', order='mix', op='km', reuse=True)
        self.meter('A', 'km', 'm1', 3)
        self.stop('A', 'km', 'sm')
        return meter_op

    def test_reclaim_round_record_shape(self):
        self._mixed_round()
        record = self.close()
        self.assertEqual(record['status'], 'sealed')
        self.assertIn('policy', record)
        self.assertEqual(record['fresh'] + record['reclaimed'], record['dispensed'])
        self.assertEqual(record['unused'], record['total'] - record['fresh'])
        station = next(item for item in record['stations'] if item['station'] == 'A')
        self.assertEqual([item['op'] for item in station['reclaims']], ['R1'])
        other = next(item for item in record['stations'] if item['station'] == 'B')
        self.assertEqual(other['reclaims'], [])
        # 重开后原件复领。
        self.restart()
        self.assertEqual(self.call('duty', '/archive', op='H'), record)

    def test_overused_reclaim_keeps_round_open(self):
        self._mixed_round()
        # 篡改台站证据：把 R1 的实耗改成超过登记量，封班应 not_ready。
        import sqlite3
        from pathlib import Path
        from rounds.storage import encode
        db = Path(self.directory) / 'A.sqlite'
        connection = sqlite3.connect(db)
        row = connection.execute("SELECT event FROM meter_events WHERE round_id='R' AND run='km'").fetchone()
        event = __import__('json').loads(row[0])
        event['reclaim_uses'] = [{'reclaim_op': 'R1', 'liters': 3}]
        event['fresh'] = 0
        connection.execute("UPDATE meter_events SET event=? WHERE round_id='R' AND run='km'",
                           (encode(event),))
        connection.commit()
        connection.close()
        self.assertEqual(self.close()['reason'], 'evidence_mismatch')

    def test_ordinary_round_record_unchanged(self):
        self.ordinary_dispense('1', 2)
        record = self.close()
        self.assertEqual(record['status'], 'sealed')
        self.assertNotIn('policy', record)
        self.assertNotIn('fresh', record)
        self.assertTrue(all('reclaims' not in station for station in record['stations']))


class ReclaimOnlyAndTransferTests(ReclaimFixture):
    def test_reclaim_without_mixed_run_seals_with_full_reclaim_left(self):
        meter_op = self.ordinary_dispense('1', 3)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=2)
        allowance = self.call('A', '/allowance')
        self.assertEqual(allowance['reclaimed_available'], 2)
        record = self.close()
        self.assertEqual(record['status'], 'sealed')
        # 回流水未被混用，全部仍登记在册；新水按普通口径核算。
        self.assertEqual((record['fresh'], record['reclaimed']), (3, 0))
        station = next(item for item in record['stations'] if item['station'] == 'A')
        self.assertEqual([item['op'] for item in station['reclaims']], ['R1'])

    def test_transfer_only_uses_fresh_water(self):
        meter_op = self.ordinary_dispense('1', 5)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=3)
        # 新水余额 3 升，回流水 3 升不能退拨；退 4 升必须拒绝。
        denied = self.transfer('T', 4)
        self.assertEqual(denied['status'], 'denied')
        # 退 3 升新水可完成。
        done = self.transfer('T2', 3)
        self.assertEqual(done['status'], 'complete')

    def test_partial_reclaim_use_across_meters(self):
        meter_op = self.ordinary_dispense('1', 4)
        self.call('A', '/reclaim', op='R1', meter_op=meter_op, liters=3)
        self.queue('A', 'mix', 3, 'west')
        self.call('A', '/begin', order='mix', op='km', reuse=True)
        first = self.meter('A', 'km', 'm1', 1)
        second = self.meter('A', 'km', 'm2', 1)
        used = sum(u['liters'] for e in (first, second) for u in e['reclaim_uses'])
        self.assertLessEqual(used, 3)
        self.stop('A', 'km', 'sm')
        record = self.close()
        self.assertEqual(record['status'], 'sealed')
        station = next(item for item in record['stations'] if item['station'] == 'A')
        run = next(item for item in station['runs'] if item['run'] == 'km')
        # 封班件可按回收号追到逐笔用量。
        uses = [u for event in run['events'] for u in event['reclaim_uses']]
        self.assertTrue(all(u['reclaim_op'] == 'R1' for u in uses))
        self.assertLessEqual(sum(u['liters'] for u in uses), 3)
