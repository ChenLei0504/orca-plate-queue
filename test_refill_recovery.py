"""Device alert recovery with fake telemetry only; never contacts a printer."""
import copy
import unittest
import test_engine as fixtures
from queue_domain import configure_print_settings


class RefillRecoveryTests(unittest.TestCase):
    setUp = fixtures.EngineTest.setUp
    tearDown = fixtures.EngineTest.tearDown
    service = fixtures.EngineTest.service
    add = fixtures.EngineTest.add
    begin = fixtures.EngineTest.begin
    status = fixtures.EngineTest.status
    finish = fixtures.EngineTest.finish

    def alert(self):
        self.transport.device['telemetry'].update(print_error=123, hms_count=1)
        self.status('PAUSE')

    def clear(self):
        self.transport.device['telemetry'].update(print_error=0, hms_count=0)

    def test_refill_resumes_original_task_then_swap_without_resubmission(self):
        active = self.begin(2)
        request_id = active['request_id']
        self.status('RUNNING')
        self.alert()
        self.now += 7200
        self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.assertEqual(active['request_id'], request_id)
        self.assertEqual(len(self.transport.requests), 1)
        self.clear()
        self.status('RUNNING')
        self.assertNotIn('device_fault_wait', active)
        self.assertEqual(len(self.transport.requests), 1)
        self.status('FINISH')
        self.assertEqual(self.s.data['phase'], 'between')
        self.s.tick()
        self.assertEqual(self.s.data['active']['kind'], 'swap')
        self.assertEqual([r['action'] for r in self.transport.requests], ['submit', 'submit'])

    def test_finish_evidence_retained_until_all_alert_fields_explicitly_clear(self):
        self.begin(2)
        self.status('RUNNING')
        self.alert()
        self.status('FINISH')
        self.assertEqual(self.s.data['active']['monitor']['terminal']['state'], 'FINISH')
        self.transport.device['telemetry'].update(print_error=0)
        self.s.tick()
        self.assertEqual(len(self.transport.requests), 1)
        self.transport.device['telemetry'].pop('hms_count')
        self.s.tick()
        self.assertIn('device_fault_wait', self.s.data['active'])
        self.clear()
        self.s.tick()
        self.assertEqual(self.s.data['phase'], 'between')

    def test_manual_pause_cannot_be_undone_by_alert_clear(self):
        self.begin(2)
        self.status('RUNNING')
        self.alert()
        self.s._hold('用户暂停队列')
        self.clear()
        self.status('FINISH')
        self.assertFalse(self.s.data['running'])
        self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests), 1)

    def test_pause_after_plate_is_preserved_through_refill(self):
        active = self.begin(2)
        self.s.set_pause_after(active['job_id'], True)
        self.status('RUNNING')
        self.alert()
        self.clear()
        self.status('FINISH')
        self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['paused_after_job'], active['job_id'])
        self.assertEqual(len(self.transport.requests), 1)

    def test_failed_plate_is_not_refill_success(self):
        self.begin(2)
        self.status('RUNNING')
        self.alert()
        self.status('FAILED')
        self.assertFalse(self.s.data['running'])
        self.clear()
        self.s.tick()
        self.assertEqual(len(self.transport.requests), 1)

    def test_foreign_task_with_alert_still_requires_review(self):
        self.begin(2)
        self.status('RUNNING')
        self.alert()
        self.status('RUNNING', tag='foreign', identity='another-job')
        self.now += 16
        self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertIn('身份', self.s.data['reason'])
        self.assertEqual(len(self.transport.requests), 1)

    def test_swap_fault_still_requires_manual_review(self):
        self.begin(2)
        self.finish()
        self.s.tick()
        self.status('RUNNING', identity='swap1')
        self.alert()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['phase'], 'recovery')
        self.assertEqual(len(self.transport.requests), 2)

    def test_restarting_while_waiting_does_not_automatically_dispatch(self):
        self.begin(2)
        self.status('RUNNING')
        self.alert()
        self.s.close()
        self.s = self.service()
        self.clear()
        self.status('FINISH')
        self.assertFalse(self.s.data['running'])
        self.assertIn('device_fault_wait', self.s.data['active'])
        self.assertEqual(len(self.transport.requests), 1)

    def test_stale_recovered_snapshot_does_not_release_wait(self):
        self.begin(2)
        self.status('RUNNING')
        self.alert()
        self.clear()
        self.transport.device['state_age_ms'] = 20000
        self.status('FINISH')
        self.assertIn('device_fault_wait', self.s.data['active'])
        self.assertEqual(len(self.transport.requests), 1)
        self.transport.device['state_age_ms'] = 0
        self.s.tick()
        self.assertEqual(self.s.data['phase'], 'between')

    def test_backup_mapping_is_resolved_again_after_refill_and_swap(self):
        backup = dict(self.transport.device['slots'][0], id='ams/0/tray/3')
        self.transport.device['slots'].append(backup)
        self.begin(2)
        next_job = self.s.waiting()[0]
        draft = copy.deepcopy(next_job['settings'])
        draft['refill'] = {'9': dict(slots=[backup['id']])}
        next_job['settings'] = configure_print_settings(next_job, draft, self.transport.snapshot(), 'fixture-a1')
        self.status('RUNNING')
        self.alert()
        self.transport.device['slots'][0]['present'] = False
        self.clear()
        self.status('FINISH')
        self.s.tick()
        self.status('RUNNING', identity='swap1')
        self.status('FINISH', identity='swap1')
        self.s.confirm_plate(self.transport.snapshot())
        self.s.tick()
        self.assertEqual(self.transport.requests[-1]['ams_mapping'][8], 3)
        self.assertEqual(next_job['settings']['mapping']['9'], 'ams/0/tray/2')
        self.assertEqual(len(self.transport.requests), 3)

    def test_empty_unconfigured_primary_still_blocks_next_model(self):
        self.begin(2)
        self.status('RUNNING')
        self.alert()
        self.transport.device['slots'][0]['present'] = False
        self.clear()
        self.status('FINISH')
        self.s.tick()
        self.status('RUNNING', identity='swap1')
        self.status('FINISH', identity='swap1')
        self.s.confirm_plate(self.transport.snapshot())
        with self.assertRaisesRegex(ValueError, '无料'):
            self.s.tick()
        self.assertEqual(len(self.transport.requests), 2)


if __name__ == '__main__':
    unittest.main()
