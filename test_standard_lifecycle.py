"""Standard API lifecycle regressions; fake transport, no printer calls."""
import unittest
import test_stage3_commands as fixtures


class StandardLifecycleTests(unittest.TestCase):
    setUp = fixtures.StandardEngineTests.setUp
    tearDown = fixtures.StandardEngineTests.tearDown
    service = fixtures.StandardEngineTests.service
    add = fixtures.StandardEngineTests.add
    begin = fixtures.StandardEngineTests.begin
    standard = fixtures.StandardEngineTests.standard
    terminal = fixtures.StandardEngineTests.terminal

    def running(self):
        self.transport.device['standard_job_id'] = 'jid1'
        self.transport.device['telemetry']['gcode_state'] = 'RUNNING'
        self.s.tick()

    def alert(self):
        self.transport.device['telemetry'].update(gcode_state='PAUSE',print_error=123,hms_count=1)
        self.s.tick()

    def clear(self):
        self.transport.device['telemetry'].update(print_error=0,hms_count=0)

    def test_stale_standard_status_keeps_reconnect_until_fresh(self):
        a=self.standard();self.running()
        self.transport.device['state_age_ms']=20000
        self.s.tick();self.s.tick()
        self.assertEqual(a['monitor']['stage'],'reconnecting')
        self.assertTrue(self.s.data.get('connection_gap'))
        self.assertEqual(len(self.transport.requests),1)
        self.transport.device['state_age_ms']=0
        self.s.tick()
        self.assertFalse(self.s.data.get('connection_gap'))
        self.assertNotEqual(a['monitor'].get('stage'),'reconnecting')
        self.assertEqual(len(self.transport.requests),1)

    def test_stop_waits_for_confirmation_and_times_out_without_retrying(self):
        active = self.standard()
        self.running()
        self.s.stop(self.transport.snapshot())
        self.now += 89
        self.s.tick()
        self.assertEqual(self.s.data['phase'], 'stopping')
        self.assertIn('等待当前任务停止确认', self.s.data['reason'])
        self.now += 1
        self.s.tick()
        self.assertEqual(self.s.data['phase'], 'recovery')
        self.assertFalse(self.s.data['running'])
        self.assertIn('尚未确认当前任务停止', self.s.data['reason'])
        self.assertEqual(self.s.data['active']['request_id'], active['request_id'])
        self.assertEqual([r['action'] for r in self.transport.requests], ['submit', 'stop'])

    def test_fresh_reconnect_restarts_finish_confirmation_window(self):
        self.standard()
        self.running()
        self.transport.device['telemetry']['gcode_state'] = 'FINISH'
        self.s.tick()
        self.transport.device['state_age_ms'] = 20000
        self.s.tick()
        self.now += 120
        self.transport.device['state_age_ms'] = 0
        self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.assertNotIn('connection_gap', self.s.data)
        self.now += 44
        self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.terminal()
        self.s.tick()
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(self.s.data['phase'], 'between')
        self.assertEqual(len(self.transport.requests), 1)

    def test_reconnect_remains_open_until_second_snapshot_is_fresh(self):
        active = self.standard()
        self.running()
        first_snapshot = self.transport.snapshot()
        self.transport.device['state_age_ms'] = 20000
        self.s.tick()
        original_events = list(self.s.data['events'])
        original_gap = dict(self.s.data['connection_gap'])
        for _ in range(3):
            self.now += 1
            self.s.tick(first_snapshot)
        self.assertEqual(self.s.data['events'], original_events)
        self.assertEqual(self.s.data['connection_gap'], original_gap)
        self.assertEqual(active['monitor']['stage'], 'reconnecting')
        self.transport.device['state_age_ms'] = 0
        self.s.tick(first_snapshot)
        self.assertEqual(len(self.s.data['events']), len(original_events) + 1)
        self.assertNotIn('connection_gap', self.s.data)
        self.assertEqual(len(self.transport.requests), 1)

    def test_initial_idle_and_previous_finish_wait_for_actual_start(self):
        a=self.standard()
        for state in ('IDLE','FINISH','FAILED'):
            self.transport.device['telemetry'].update(gcode_state=state,subtask_name='previous')
            self.s.tick()
            self.assertTrue(self.s.data['running'])
            self.assertFalse(a['seen_running'])
        self.transport.device['telemetry']['subtask_name']=a['tag']
        self.running()
        self.assertTrue(a['seen_running'])
        self.terminal();self.s.tick()
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_start_timeout_is_bounded_and_does_not_redispatch(self):
        a=self.standard();key=a['request_id']
        self.transport.device['telemetry']['gcode_state']='IDLE'
        self.s.tick();self.now+=599;self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.now+=1;self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(a['request_id'],key)
        self.assertEqual(len(self.transport.requests),1)

    def test_correlated_preparing_has_no_start_deadline(self):
        a=self.standard()
        self.transport.device.update(standard_job_id='jid1')
        self.transport.device['telemetry']['gcode_state']='PREPARE'
        self.s.tick();self.now+=900;self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.assertTrue(a['standard_seen_active']);self.assertFalse(a['seen_running'])
        self.assertEqual(len(self.transport.requests),1)

    def test_late_terminal_evidence_resolves_without_manual_resume(self):
        self.standard();self.running()
        self.transport.device['telemetry']['gcode_state']='FINISH'
        self.s.tick();self.now+=44;self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.terminal();self.s.tick()
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_missing_terminal_evidence_still_requires_review(self):
        self.standard();self.running()
        self.transport.device['telemetry']['gcode_state']='FINISH'
        self.s.tick();self.now+=45;self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertIn('完成证据',self.s.data['reason'])
        self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_refill_keeps_original_job_then_accepts_matched_completion(self):
        a=self.standard();self.running();key=a['request_id'];self.alert()
        self.now+=7200;self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.assertEqual(a['request_id'],key)
        self.clear();self.running();self.terminal();self.s.tick()
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(self.s.data['phase'],'between')
        self.assertEqual(len(self.transport.requests),1)

    def test_finish_waits_for_explicit_clear_of_every_reported_fault(self):
        a=self.standard();self.running();self.alert();self.terminal();self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.assertEqual(a['standard_observation']['job']['state'],'completed')
        self.transport.device['telemetry'].update(print_error=0)
        self.transport.device['telemetry'].pop('hms_count')
        self.now+=7200;self.s.tick()
        self.assertTrue(self.s.data['running']);self.assertIsNotNone(self.s.data['active'])
        self.clear();self.s.tick()
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_manual_pause_not_reversed_by_refill_recovery(self):
        self.standard();self.running();self.alert();self.s._hold('用户暂停队列')
        self.clear();self.terminal();self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_pause_after_plate_survives_refill(self):
        a=self.standard();self.s.set_pause_after(a['job_id'],True)
        self.running();self.alert();self.clear();self.terminal();self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['paused_after_job'],a['job_id'])
        self.assertEqual(len(self.transport.requests),1)

    def test_restart_does_not_send_or_automatically_resume_alert_wait(self):
        a=self.standard();self.running();self.alert();self.s.close();self.s=self.service()
        self.clear();self.terminal();self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['active']['request_id'],a['request_id'])
        self.assertIn('device_fault_wait',self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_swap_fault_requires_review(self):
        a=self.standard();a.update(kind='swap',job_id=None)
        self.running();self.alert()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(len(self.transport.requests),1)

    def test_failed_task_with_fault_is_not_auto_refill_recovery(self):
        self.standard();self.running();self.alert()
        self.observed['job']['state']='failed';self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.clear();self.terminal();self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_known_foreign_task_blocks_even_during_fault_wait(self):
        self.standard();self.running();self.alert()
        self.transport.device['standard_job_id']='foreign';self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertIn('身份',self.s.data['reason'])
        self.assertEqual(len(self.transport.requests),1)

    def test_stale_fault_clear_does_not_accept_completion(self):
        self.standard();self.running();self.alert();self.clear();self.terminal()
        self.transport.device['state_age_ms']=16000;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.transport.device['state_age_ms']=0;self.s.tick()
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_unchanged_wait_does_not_write_storage_every_poll(self):
        from unittest.mock import patch
        self.standard();self.transport.device['telemetry']['gcode_state']='IDLE';self.s.tick()
        with patch.object(self.s,'_save',wraps=self.s._save) as save:
            self.s.tick();self.s.tick()
            save.assert_not_called()
        self.running();self.alert()
        with patch.object(self.s,'_save',wraps=self.s._save) as save:
            self.s.tick();self.s.tick()
            save.assert_not_called()

    def test_not_sent_failure_does_not_wait_for_start(self):
        self.standard();self.observed['receipt'].update(state='failed',dispatch='not_sent')
        self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertIn('未发送',self.s.data['reason'])
        self.assertEqual(len(self.transport.requests),1)

    def test_pr11_current_shape_waits_with_specific_reason(self):
        self.standard();self.terminal()
        self.observed['job']['terminal'].update(quiescent=False,error_code=None)
        self.s.tick();self.now+=45;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertFalse(self.s.data['running'])
        self.assertIn('结束代码',self.s.data['reason'])
        self.assertEqual(len(self.transport.requests),1)

    def test_missing_or_non_boolean_quiescence_never_authorizes_advance(self):
        self.standard();self.terminal()
        for value in (None,0,1,'true',False):
            with self.subTest(value=value):
                self.observed['job']['terminal']['quiescent']=value
                self.s.tick()
                self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_null_error_is_not_coerced_to_success_after_quiescence(self):
        self.standard();self.terminal()
        self.observed['job']['terminal']['error_code']=None
        self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertIn('错误码',self.s.data['reason'])
        self.assertIsNone(self.s.data['active']['standard_observation']['job']['terminal']['error_code'])

    def test_terminal_snapshot_must_independently_be_idle(self):
        self.standard();self.terminal()
        for state in ('busy','unknown','offline',None):
            with self.subTest(state=state):
                self.transport.device['standard_state']=state;self.s.tick()
                self.assertIsNotNone(self.s.data['active'])
                self.assertIn('明确空闲',self.s.data['reason'])
        self.transport.device['standard_state']='idle';self.s.tick()
        self.assertIsNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_terminal_requires_online_fresh_snapshot(self):
        self.standard();self.terminal()
        self.transport.device['online']=False;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.transport.device.update(online=True,state_age_ms=15001);self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.transport.device['state_age_ms']=0;self.s.tick()
        self.assertIsNone(self.s.data['active'])

    def test_reconciled_source_is_not_printer_report(self):
        self.standard();self.terminal()
        self.observed['job']['terminal']['source']='reconciled';self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_library_restart_receipt_does_not_reuse_saved_terminal(self):
        a=self.standard();self.terminal()
        self.observed['job']['terminal']['quiescent']=False;self.s.tick()
        self.assertEqual(a['standard_observation']['job']['state'],'completed')
        self.observed['job'].update(state='printing',terminal=None)
        self.transport.device.update(connection_generation='g2',standard_job_id='',standard_state='idle')
        self.transport.device['telemetry']['gcode_state']='IDLE'
        self.s.tick();self.now+=45;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertIsNone(a['standard_observation']['job']['terminal'])
        self.assertEqual(len(self.transport.requests),1)

    def test_unknown_after_idle_never_becomes_success(self):
        self.standard();self.running()
        self.transport.device.update(standard_job_id='',standard_state='idle')
        self.transport.device['telemetry']['gcode_state']='IDLE'
        self.observed['job'].update(state='unknown',terminal=None)
        self.s.tick();self.now+=45;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertFalse(self.s.data['running'])
        self.assertEqual(len(self.transport.requests),1)

    def test_external_job_with_same_name_never_becomes_our_job(self):
        a=self.standard();self.running()
        self.transport.device['standard_job_id']=''
        self.transport.device['telemetry'].update(gcode_state='RUNNING',subtask_name=a['tag'],mc_percent=100)
        self.observed['job'].update(state='unknown',terminal=None)
        self.s.tick();self.now+=45;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)

    def test_complete_evidence_dispatches_one_distinct_swap_only(self):
        from queue_domain import blank_print_settings
        a=self.standard();original_key=a['request_id']
        from test_none_swap import archive
        from swap_support import inspect_user_swap_file
        swap=self.s.freeze(inspect_user_swap_file(str(archive(self.root/'pr11-swap.3mf'))))
        swap.update(enabled=True,no_auto_feed=True,no_auto_feed_confirmed_sha256=swap['sha256'])
        self.s.data['a1_swap']=swap
        settings=blank_print_settings('fixture-a1')
        settings.update(source='none',mapping={},options=dict(bed_leveling=False,flow_calibration=False,timelapse=False))
        swap['settings']=settings
        self.transport.device.update(command_kinds=['print'],supply_modes=['none'])
        self.terminal();self.s.tick()
        self.assertEqual(self.s.data['phase'],'between')
        self.s.tick()
        self.assertEqual(len(self.transport.requests),2)
        self.assertEqual(self.s.data['active']['kind'],'swap')
        self.assertNotEqual(self.transport.requests[-1]['request_id'],original_key)
        self.observed=dict(receipt=dict(state='succeeded',dispatch='confirmed'),job=dict(job_id='swap-job',state='printing',terminal=None))
        self.s.tick();self.s.tick()
        self.assertEqual(len(self.transport.requests),2)

    def test_next_submit_rechecks_idle_even_after_valid_completion(self):
        self.standard();self.terminal();self.s.tick()
        self.transport.device['standard_state']='busy'
        with self.assertRaisesRegex(ValueError,'空闲'):
            self.s._idle(self.transport.snapshot())
        self.assertEqual(len(self.transport.requests),1)


    def test_snapshot_is_rechecked_after_receipt_query(self):
        import copy
        self.standard();self.terminal()
        def observe(binding):
            self.transport.device['state_age_ms']=16000
            return copy.deepcopy(self.observed)
        self.transport.observe_submission=observe
        self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)


if __name__=='__main__':unittest.main()
