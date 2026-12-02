"""Queue-owned lifecycle acceptance over fake C replies, no real printers."""
import copy
import unittest
import test_correlated_pipeline as fixtures
from open_bamboo_api import QueueApiError


class OwnedCompletionTests(unittest.TestCase):
    setUp=fixtures.CorrelatedPipelineTests.setUp
    tearDown=fixtures.CorrelatedPipelineTests.tearDown
    service=fixtures.CorrelatedPipelineTests.service
    set_state=fixtures.CorrelatedPipelineTests.set_state
    device=fixtures.CorrelatedPipelineTests.device
    configure_swap=fixtures.CorrelatedPipelineTests.configure_swap
    add_next=fixtures.CorrelatedPipelineTests.add_next
    report=fixtures.CorrelatedPipelineTests.report
    mutate_after_job_get=fixtures.CorrelatedPipelineTests.mutate_after_job_get

    def live(self):
        self.a=self.s.data['active']
        self.set_state('printing',key='printer-'+self.a['request_id']); self.s.tick()

    def finish_local(self):
        self.set_state('completed',key='printer-'+self.a['request_id']); self.s.tick()

    def settle(self):
        self.now+=self.s.LOCAL_FINISH_SETTLE_SECONDS
        self.api.refresh(); self.s.tick()

    def test_restored_standard_connection_clears_legacy_badge_and_keeps_job(self):
        self.add_next(); self.configure_swap(); self.live()
        key=self.a['request_id']; monitor=copy.deepcopy(self.a['local_monitor'])
        self.s._wait_for_connection()
        self.assertEqual(self.a['monitor']['stage'],'reconnecting')
        self.s.tick()
        self.assertNotIn('connection_gap',self.s.data)
        self.assertNotEqual(self.a.get('monitor',{}).get('stage'),'reconnecting')
        self.assertEqual(self.a['local_monitor'],monitor)
        self.assertEqual(self.a['request_id'],key)
        self.assertEqual(len(self.host.submits),1)
        self.assertEqual(self.s.data['reason'],'')
        self.finish_local(); self.settle()
        self.assertEqual(self.s.data['phase'],'between')
        self.s.tick()
        self.assertEqual(self.s.data['active']['kind'],'swap')
        self.assertEqual(len(self.host.submits),2)

    def test_existing_stale_reconnect_badge_is_repaired_without_a_new_outage(self):
        self.live()
        self.a['monitor']={'stage':'reconnecting','connection_gap_since':123,'evidence':['keep']}
        self.assertFalse(self.s.data.get('connection_gap'))
        self.s.tick()
        self.assertNotEqual(self.a['monitor'].get('stage'),'reconnecting')
        self.assertNotIn('connection_gap_since',self.a['monitor'])
        self.assertEqual(self.a['monitor']['evidence'],['keep'])
        self.assertEqual(self.a['local_monitor']['stage'],'printing')
        self.assertEqual(len(self.host.submits),1)

    def test_old_library_completes_two_models_and_swap_without_native_terminal(self):
        self.add_next();self.configure_swap()
        for index,kind in enumerate(('model','swap','model')):
            if index:self.s.tick()
            self.assertEqual(self.s.data['active']['kind'],kind)
            self.live(); self.finish_local()
            self.assertIsNotNone(self.s.data['active'])
            self.assertEqual(self.s.data['active']['local_completion']['state'],'settling')
            self.settle(); self.assertIsNone(self.s.data['active'])
        for _ in range(3):self.s.tick()
        self.assertEqual(self.s.data['phase'],'completed');self.assertFalse(self.s.data['running'])
        self.assertEqual(len(self.host.submits),3)
        self.assertEqual(len({p['idempotency_key'] for p in self.host.submits}),3)
        decisions=[r for r in self.s.data['journal'] if r['action']=='completion']
        self.assertEqual(len(decisions),3)
        self.assertTrue(all(r['completion_decision']['source']=='queue_device_history' for r in decisions))
        self.assertTrue(all(r['standard_observation']['job']['terminal'] is None for r in decisions))
        self.assertTrue(all(not r['local_monitor']['end_execution_verified'] for r in decisions))

    def test_no_start_or_name_only_or_previous_finish_never_completes(self):
        self.finish_local();self.settle()
        self.assertIsNotNone(self.s.data['active']);self.assertFalse(self.s._local_started)

    def test_no_extra_commands_or_reused_keys_while_settling(self):
        self.live();self.finish_local()
        for _ in range(20):self.s.tick()
        self.assertIsNotNone(self.s.data['active']);self.assertEqual(len(self.host.submits),1)
        self.settle();self.assertIsNone(self.s.data['active'])

    def test_pause_after_plate_and_manual_mode_still_apply(self):
        self.add_next();self.configure_swap();self.s.set_pause_after('pipeline',True)
        self.live();self.finish_local();self.settle();self.s.tick()
        self.assertEqual(self.s.data['phase'],'paused');self.assertFalse(self.s.data['running'])
        self.assertEqual(self.s.job('next')['status'],'等待');self.assertEqual(len(self.host.submits),1)

    def test_native_negative_terminal_cannot_be_overridden(self):
        self.live();self.finish_local()
        jid=self.host.receipts[self.a['request_id']]['job_id']
        for state,proof in [('completed',dict(quiescent=False)),('completed',dict(quiescent=True,error_code=None)),('failed',None),('cancelled',None),('unknown',None)]:
            self.host.jobs[jid].update(state=state,terminal=proof)
            self.settle();self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.host.submits),1)

    def test_receipt_uncertain_never_advances_even_after_printer_finish(self):
        self.live();self.finish_local()
        self.host.receipts[self.a['request_id']].update(state='unknown',dispatch='may_have_been_sent')
        self.settle();self.assertIsNotNone(self.s.data['active'])
        self.assertNotIn('local_completion',self.a)

    def test_idle_without_explicit_finish_never_becomes_success(self):
        self.live();self.host.printers['a1'].update(state='idle',job=None)
        self.settle();self.settle();self.assertIsNotNone(self.s.data['active'])

    def test_foreign_job_after_finish_requires_review(self):
        self.live();self.finish_local();self.set_state('printing',tag='external',key='other')
        self.settle();self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(self.a['local_monitor']['stage'],'review')

    def test_finished_job_regression_cannot_be_smoothed_into_success(self):
        self.live();self.finish_local();self.set_state('printing',key='printer-'+self.a['request_id'])
        self.s.tick();self.finish_local();self.settle()
        self.assertIsNotNone(self.s.data['active']);self.assertEqual(self.a['local_monitor']['stage'],'review')

    def test_stale_state_resets_idle_interval(self):
        self.live();self.finish_local()
        self.host.printers['a1']['status_age_ms']=16000;self.settle()
        self.host.printers['a1']['status_age_ms']=40;self.api.refresh();self.now+=1;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.settle();self.assertIsNone(self.s.data['active'])

    def test_restart_retained_finish_cannot_reuse_running_history_or_timer(self):
        self.live();self.finish_local()
        connection,inspect=self.s.connection,self.s.inspect_model
        self.s.close();self.s=self.service();self.s.connection=connection;self.s.inspect_model=inspect
        self.assertFalse(self.s.data['running'])
        self.s.resume_monitor(self.provider.snapshot());self.settle()
        self.assertIsNotNone(self.s.data['active']);self.assertFalse(self.s._local_started)
        self.assertEqual(len(self.host.submits),1)

    def test_optional_job_get_not_supported_uses_owned_observation(self):
        original=self.host.result
        def result(request):
            if request['op']=='job.get':raise AssertionError('optional query must not be called')
            value=original(request)
            if request['op']=='capabilities':value['operations'].remove('job.get')
            return value
        self.host.result=result
        self.live();self.finish_local();self.settle()
        self.assertIsNone(self.s.data['active']);self.assertEqual(len(self.host.submits),1)

    def test_job_get_not_supported_response_uses_owned_observation(self):
        original=self.api._request
        def request(op,*args,**kw):
            if op=='job.get':raise QueueApiError('not_supported')
            return original(op,*args,**kw)
        self.api._request=request
        self.live();self.finish_local();self.settle()
        self.assertIsNone(self.s.data['active'])

    def test_post_query_external_job_blocks_owned_path(self):
        self.live();self.finish_local()
        self.mutate_after_job_get(lambda:self.host.printers['a1'].update(state='busy',job=dict(
            job_key='foreign',task_tag='other',state='printing')))
        self.settle();self.assertIsNotNone(self.s.data['active']);self.assertEqual(len(self.host.submits),1)

    def test_operator_pause_never_turns_into_automatic_continuation(self):
        self.live();self.finish_local();self.s._hold('用户暂停队列');self.settle()
        self.assertIsNotNone(self.s.data['active']);self.assertFalse(self.s.data['running'])

    def test_malformed_native_terminal_is_not_treated_as_missing_support(self):
        self.live();self.finish_local()
        jid=self.host.receipts[self.a['request_id']]['job_id']
        self.host.jobs[jid]['terminal']='invalid'
        self.settle();self.assertIsNotNone(self.s.data['active'])
        self.assertFalse(self.s.data['running']);self.assertEqual(len(self.host.submits),1)

    def test_complete_native_evidence_remains_preferred_without_local_delay(self):
        self.report();self.s.tick();self.report('completed');self.s.tick()
        self.assertIsNone(self.s.data['active'])
        record=next(r for r in reversed(self.s.data['journal']) if r['action']=='completion')
        self.assertEqual(record['completion_decision']['source'],'native_correlated')

    def native_previous_finish(self):
        jid=self.host.receipts[self.s.data['active']['request_id']]['job_id']
        self.host.jobs[jid].update(state='completed',job_key='previous-printer-task',terminal=dict(
            state='completed',error_code=0,observed_at='2026-12-01T12:06:09Z',
            source='printer_report',correlation='matched',connection_generation='connection-1',quiescent=True))

    def test_positive_receipt_without_snapshot_job_id_does_not_block_owned_finish(self):
        self.native_previous_finish();self.live()
        self.assertIsNotNone(self.s.data['active'])
        self.finish_local();self.settle()
        self.assertIsNone(self.s.data['active'])
        result=next(r for r in reversed(self.s.data['journal']) if r['action']=='completion')
        self.assertEqual(result['completion_decision']['source'],'queue_device_history')
        self.assertEqual(result['standard_observation']['job']['job_key'],'previous-printer-task')
        self.assertEqual(len(self.host.submits),1)

    def test_old_positive_terminal_during_initial_idle_cannot_finish_new_attempt(self):
        self.native_previous_finish();self.host.printers['a1'].update(state='idle',job=None)
        self.api.refresh();self.now+=1;self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
        self.now+=60;self.api.refresh();self.s.tick()
        self.assertTrue(self.s.data['running']);self.assertEqual(len(self.host.submits),1)

    def test_positive_receipt_does_not_finish_a_currently_running_plate(self):
        self.native_previous_finish();self.live();self.settle();self.settle()
        self.assertIsNotNone(self.s.data['active']);self.assertTrue(self.s.data['running'])
        self.assertEqual(len(self.host.submits),1)

    def test_mixed_native_receipts_and_owned_history_complete_entire_queue(self):
        self.add_next();self.configure_swap()
        for index,kind in enumerate(('model','swap','model')):
            if index:self.s.tick()
            self.assertEqual(self.s.data['active']['kind'],kind)
            self.native_previous_finish();self.live();self.finish_local();self.settle()
            self.assertIsNone(self.s.data['active'])
        self.s.tick();self.assertEqual(self.s.data['phase'],'completed')
        self.assertEqual(len(self.host.submits),3)
        self.assertEqual(len({p['idempotency_key'] for p in self.host.submits}),3)
        self.assertEqual([p['command']['payload']['supply'] for p in self.host.submits],['ams','none','ams'])

    def test_start_and_finish_events_after_preparing_grant_current_runtime_history(self):
        self.set_state('preparing');self.s.tick()
        self.assertFalse(self.a['local_monitor']['seen_running'])
        key='printer-'+self.a['request_id']
        events=[]
        for i,state in enumerate(('printing','completed'),1):
            e=self.host.event(device='a1',cursor='owned'+str(i))
            e['data'].update(connection_generation='g1',job=dict(state=state,job_key=key,task_tag=self.a['tag']))
            events.append(e)
        self.host.event_batches=[dict(next_cursor='owned2',has_more=False,events=events)]
        self.finish_local();self.settle()
        self.assertIsNone(self.s.data['active']);self.assertEqual(len(self.host.submits),1)


if __name__=='__main__':unittest.main()
