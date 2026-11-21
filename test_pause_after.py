"""Pause points never send pause/stop commands to a real or fake printer."""
import copy
import unittest
import test_engine as fixtures

class PauseAfterTests(unittest.TestCase):
    setUp = fixtures.EngineTest.setUp
    tearDown = fixtures.EngineTest.tearDown
    service = fixtures.EngineTest.service
    add = fixtures.EngineTest.add
    begin = fixtures.EngineTest.begin
    status = fixtures.EngineTest.status
    finish = fixtures.EngineTest.finish

    def test_read_only_observations_never_finish_or_control_existing_task(self):
        self.begin(2)
        before = copy.deepcopy(self.transport.requests)
        connection = self.transport.snapshot()
        connection.update(read_only=True, can_submit=False)
        connection['devices'][0]['telemetry'].update(gcode_state='FINISH', mc_percent=100)
        self.s.tick(connection)
        self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(self.transport.requests, before)
        with self.assertRaises(ValueError): self.s.control(connection, 'pause')
        self.assertEqual(self.transport.requests, before)

    def test_current_plate_finishes_without_swap_or_next_submit(self):
        active = self.begin(2)
        before = copy.deepcopy(self.transport.requests)
        self.s.set_pause_after(active['job_id'], True)
        self.assertTrue(self.s.data['running'])
        self.assertEqual(self.transport.requests, before)
        self.finish()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['phase'], 'paused')
        self.assertTrue(self.s.data['dirty_plate'])
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(self.s.job(active['job_id'])['status'], '已完成')
        self.assertFalse(self.s.job(active['job_id']).get('pause_after'))
        self.s.tick()
        self.assertEqual(self.transport.requests, before)
        self.assertEqual(len(self.s.waiting()), 1)

    def test_future_pause_follows_job_when_reordered(self):
        self.begin(3)
        target = self.s.waiting()[-1]
        self.s.set_pause_after(target['id'], True)
        # Move that task immediately after the active plate.
        self.s.commit(lambda: self.s.data['jobs'].insert(1, self.s.data['jobs'].pop()))
        self.finish()
        self.assertTrue(self.s.data['running'])
        self.s.tick()  # swap
        self.finish()
        self.s.confirm_plate(self.transport.snapshot())
        self.s.tick()
        self.assertEqual(self.s.data['active']['job_id'], target['id'])
        self.finish()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(len(self.s.waiting()), 1)

    def test_cancel_pause_restores_normal_completion_flow(self):
        active = self.begin(2)
        self.s.set_pause_after(active['job_id'], True)
        self.s.set_pause_after(active['job_id'], False)
        self.finish()
        self.assertTrue(self.s.data['running'])
        self.assertEqual(self.s.data['phase'], 'between')

    def test_pause_persists_through_restart_and_monitor_recovery(self):
        active = self.begin(2)
        self.status('RUNNING')
        self.s.set_pause_after(active['job_id'], True)
        self.s.close()
        self.s = self.service()
        self.assertTrue(self.s.job(active['job_id'])['pause_after'])
        self.s.resume_monitor(self.transport.snapshot())
        self.status('FINISH')
        self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['phase'], 'paused')
        self.assertEqual(len(self.transport.requests), 1)

    def test_resume_automatic_queue_sends_swap_before_next_model(self):
        active = self.begin(2)
        self.s.set_pause_after(active['job_id'], True)
        self.finish()
        self.s.start(self.transport.snapshot(), swap_first=True)
        self.assertNotIn('paused_after_job', self.s.data)
        self.s.tick()
        self.assertEqual(self.s.data['active']['kind'], 'swap')
        self.assertEqual(len(self.transport.requests), 2)

    def test_manual_queue_requires_empty_plate_confirmation_to_resume(self):
        self.s.data['plate_mode'] = 'manual'
        active = self.begin(2)
        self.s.set_pause_after(active['job_id'], True)
        self.finish()
        with self.assertRaises(ValueError): self.s.start(self.transport.snapshot())
        self.s.start(self.transport.snapshot(), bed_clear=True)
        self.s.tick()
        self.assertEqual(self.s.data['active']['kind'], 'model')
        self.assertEqual(len(self.transport.requests), 2)

    def test_completed_target_race_rejected_without_printer_commands(self):
        active = self.begin(2)
        self.finish()
        before = copy.deepcopy(self.transport.requests)
        with self.assertRaises(ValueError): self.s.set_pause_after(active['job_id'], True)
        self.assertEqual(self.transport.requests, before)

    def test_invalid_target_and_non_boolean_do_not_change_state(self):
        row = self.add()
        before = self.s.snapshot()
        for target, value in [(row['id'], 'false'), ('missing', True)]:
            with self.assertRaises(ValueError): self.s.set_pause_after(target, value)
        self.assertEqual(self.s.snapshot(), before)
        self.assertFalse(self.transport.requests)

    def test_stop_and_continue_still_respects_pause_boundary(self):
        active = self.begin(2)
        self.s.set_pause_after(active['job_id'], True)
        self.s.data['active']['stop_intent'] = 'continue'
        self.s._finish(stopped=True)
        self.assertFalse(self.s.data['running'])
        self.assertTrue(self.s.data['dirty_plate'])

    def test_last_plate_pause_does_not_create_another_task(self):
        active = self.begin()
        self.s.set_pause_after(active['job_id'], True)
        self.finish()
        self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(len(self.s.waiting()), 0)
        self.assertEqual(len(self.transport.requests), 1)

    def test_saving_failure_rolls_back_pause_setting(self):
        row = self.add()
        original = self.s._save
        self.s._save = lambda: (_ for _ in ()).throw(OSError('fixture disk failure'))
        try:
            with self.assertRaises(OSError): self.s.set_pause_after(row['id'], True)
        finally: self.s._save = original
        self.assertFalse(self.s.job(row['id']).get('pause_after'))
        self.assertFalse(self.transport.requests)

if __name__ == '__main__': unittest.main()
