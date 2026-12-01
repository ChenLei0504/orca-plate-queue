"""One-shot swap runs: fake transport, no real printer calls."""
import copy
from contextlib import contextmanager
from pathlib import Path
import unittest
import test_none_swap as none_fixtures
import test_engine as engine_fixtures

class SingleSwapTests(unittest.TestCase):
    setUp=engine_fixtures.EngineTest.setUp
    tearDown=engine_fixtures.EngineTest.tearDown
    service=engine_fixtures.EngineTest.service
    add=engine_fixtures.EngineTest.add
    configure=none_fixtures.NoneEngineTests.configure

    def ready(self):
        asset=self.configure();self.s.data.update(running=False,phase='paused')
        return asset

    def run_once(self,asset,**kw):
        args=dict(connection=self.transport.snapshot(),device_id='fixture-a1',sha256=asset['sha256'],confirmed=True,test_id='single_swap_12345678')
        args.update(kw);self.s.run_swap_test(**args)

    def test_empty_queue_preflight_never_dispatches(self):
        a=self.ready();self.s.check_swap_test(self.transport.snapshot(),'fixture-a1',a['sha256'])
        self.assertFalse(self.s.data['jobs']);self.assertFalse(self.transport.requests)

    def test_single_none_swap_is_persisted_before_submit(self):
        a=self.ready();original=self.transport.command
        def send(req):
            self.assertEqual(self.s.snapshot()['active']['swap_test_id'],'single_swap_12345678')
            self.assertTrue(self.s.data['running'])
            return original(req)
        self.transport.command=send;self.run_once(a)
        self.assertEqual(len(self.transport.requests),1)
        self.assertEqual(self.transport.requests[0]['supply'],'none')
        self.assertEqual(self.transport.requests[0]['ams_mapping'],[])
        self.assertEqual(self.s.data['active']['kind'],'swap')

    def test_success_never_starts_queued_print_even_with_auto_enabled(self):
        a=self.ready();self.add();before=copy.deepcopy(self.s.data['jobs'])
        self.s.data['auto_after_swap']=True;self.run_once(a)
        active=self.s.data['active'];self.transport.device.update(standard_job_id='swap1')
        self.transport.device['telemetry'].update(gcode_state='FINISH',subtask_name=active['tag'])
        self.transport.observe_submission=lambda b:dict(receipt=dict(state='succeeded',dispatch='confirmed'),job=dict(job_id='swap1',state='completed',terminal=dict(state='completed',source='printer_report',correlation='matched',quiescent=True,error_code=0,connection_generation='g1',observed_at='2026-11-27T01:00:00Z')))
        self.s.tick();self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertIsNone(self.s.data['active'])
        self.assertEqual(self.s.data['phase'],'paused');self.assertEqual(self.s.data['jobs'],before)
        self.assertEqual(len(self.transport.requests),1)
        with self.assertRaises(ValueError):self.run_once(a)

    def test_duplicate_click_is_not_second_dispatch(self):
        a=self.ready();self.run_once(a)
        with self.assertRaises(ValueError):self.run_once(a)
        with self.assertRaises(ValueError):self.run_once(a,test_id='another_test_123456')
        self.assertEqual(len(self.transport.requests),1)

    def test_busy_offline_stale_wrong_model_and_unknown_idle_reject(self):
        a=self.ready();base=copy.deepcopy(self.transport.device)
        for changes in ({'online':False},{'state_age_ms':16000},{'model':'C12'},{'standard_state':'busy'},{'telemetry':{'gcode_state':'RUNNING'}}):
            with self.subTest(changes=changes):
                self.transport.value['devices'][0]={**copy.deepcopy(base),**changes}
                with self.assertRaises(ValueError):self.run_once(a)
        self.assertFalse(self.transport.requests)

    def test_confirmation_device_and_file_are_bound(self):
        a=self.ready()
        for changes in ({'confirmed':False},{'device_id':'other'},{'sha256':'b'*64},{'test_id':''}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):self.run_once(a,**changes)
        Path(a['path']).write_bytes(b'changed')
        with self.assertRaises(ValueError):self.run_once(a)
        self.assertFalse(self.transport.requests)

    def test_upload_lane_busy_does_not_arm_queue(self):
        a=self.ready()
        @contextmanager
        def slot():yield False
        self.transport.upload_slot=slot
        with self.assertRaises(ValueError):self.run_once(a)
        self.assertFalse(self.s.data['running']);self.assertIsNone(self.s.data['active'])
        self.s.tick();self.assertFalse(self.transport.requests)

    def test_restart_keeps_test_identity_and_never_resends(self):
        a=self.ready();self.run_once(a);self.s.close();self.s=self.service();self.s.tick()
        self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['active']['swap_test_id'],'single_swap_12345678')
        with self.assertRaises(ValueError):self.run_once(a)
        self.assertEqual(len(self.transport.requests),1)

    def test_non_quiescent_test_never_advances(self):
        a=self.ready();self.run_once(a);active=self.s.data['active']
        self.transport.device.update(standard_job_id='swap1')
        self.transport.device['telemetry'].update(gcode_state='FINISH',subtask_name=active['tag'])
        self.transport.observe_submission=lambda b:dict(receipt=dict(state='succeeded',dispatch='confirmed'),job=dict(job_id='swap1',state='completed',terminal=dict(state='completed',source='printer_report',correlation='matched',quiescent=False,error_code=0,connection_generation='g1',observed_at='2026-11-27T01:00:00Z')))
        self.s.tick();self.now+=45;self.s.tick()
        self.assertIsNotNone(self.s.data['active']);self.assertFalse(self.s.data['running'])
        self.assertEqual(len(self.transport.requests),1)

    def test_legacy_single_swap_stops_regardless_of_queue_auto_setting(self):
        a=self.s.data['a1_swap'];self.s.data['auto_after_swap']=True;self.add()
        self.run_once(a);self.s._finish();self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertEqual(len(self.transport.requests),1)

    def prepare_review(self):
        asset=self.ready();self.add();self.run_once(asset)
        a=self.s.data['active'];a['local_monitor']=dict(terminal='completed',stage='terminal_observed',seen_running=True,end_execution_verified=False)
        self.transport.device['telemetry'].update(gcode_state='FINISH',subtask_name=a['tag'])
        return a

    def confirm_test(self,a,**changes):
        args=dict(connection=self.transport.snapshot(),device_id='fixture-a1',attempt_id=a['request_id'],confirmed=True)
        args.update(changes);self.s.finish_swap_test(**args)

    def test_operator_review_only_finishes_test_and_persists(self):
        a=self.prepare_review();jobs=copy.deepcopy(self.s.data['jobs'])
        self.confirm_test(a);self.s.tick()
        self.assertIsNone(self.s.data['active']);self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.data['phase'],'paused');self.assertTrue(self.s.data['dirty_plate'])
        self.assertEqual(self.s.data['jobs'],jobs);self.assertEqual(len(self.transport.requests),1)
        record=self.s.data['journal'][-1]
        self.assertEqual(record['outcome'],'operator_confirmed');self.assertTrue(record['operator_confirmed_end'])
        self.assertFalse(record['local_monitor']['end_execution_verified'])
        with self.assertRaises(ValueError):self.confirm_test(a)
        self.s.close();self.s=self.service();self.s.tick()
        self.assertIsNone(self.s.data['active']);self.assertEqual(len(self.transport.requests),1)

    def test_review_rejects_wrong_attempt_device_and_missing_confirmation(self):
        a=self.prepare_review()
        for kw in ({'attempt_id':'old'},{'device_id':'other'},{'confirmed':False},{'confirmed':1}):
            with self.subTest(kw=kw),self.assertRaises(ValueError):self.confirm_test(a,**kw)
        self.assertIsNotNone(self.s.data['active']);self.assertEqual(len(self.transport.requests),1)

    def test_review_rejects_missing_or_conflicting_completion(self):
        a=self.prepare_review()
        for monitor in ({},{'terminal':'completed','stage':'review','seen_running':True},{'terminal':'failed','stage':'terminal_observed','seen_running':True},{'terminal':'completed','stage':'terminal_observed','seen_running':False}):
            a['local_monitor']=monitor
            with self.subTest(monitor=monitor),self.assertRaises(ValueError):self.confirm_test(a)
        self.assertEqual(len(self.transport.requests),1)

    def test_review_rechecks_device_after_observation(self):
        a=self.prepare_review();base=copy.deepcopy(self.transport.device)
        for change in ({'online':False},{'state_age_ms':16000},{'standard_state':'busy'},{'telemetry':dict(base['telemetry'],gcode_state='RUNNING')},{'telemetry':dict(base['telemetry'],subtask_name='another-job')}):
            self.transport.value['devices'][0]={**copy.deepcopy(base),**change}
            with self.subTest(change=change),self.assertRaises(ValueError):self.confirm_test(a)
        self.assertIsNotNone(self.s.data['active']);self.assertEqual(len(self.transport.requests),1)

    def test_review_cannot_finish_normal_swap_or_model(self):
        a=self.prepare_review();a.pop('swap_test_id')
        with self.assertRaises(ValueError):self.confirm_test(a)
        a.update(swap_test_id='test',kind='model')
        with self.assertRaises(ValueError):self.confirm_test(a)

if __name__=='__main__':unittest.main()
