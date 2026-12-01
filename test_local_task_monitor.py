"""Queue-owned lifecycle observations; no networking or printer operations."""
import copy
import unittest
from local_task_monitor import reduce_local_task
from open_bamboo_commands import OpenBambooCommands
import test_stage3_commands as command_fixtures
import test_standard_lifecycle as lifecycle_fixtures

def observation(device='a1', job=None, events=(), **kw):
    return dict(device_id=device,epoch='process1',generation='g1',gaps=0,
                sequence=len(events),fresh=True,device_state='idle',job=job,
                events=list(events),**kw)

def job(state='printing',key='native1',tag='oq_ours'):
    return dict(state=state,job_key=key,task_tag=tag)

def event(seq,state='printing',**kw):
    return dict(sequence=seq,generation='g1',source='printer_report',job=job(state,**kw))

class LocalMonitorTests(unittest.TestCase):
    def reduce(self,previous=None,**kw):return reduce_local_task(previous,observation(**kw),'oq_ours')
    def test_running_then_completed_records_but_never_certifies_end_execution(self):
        m=self.reduce(job=job('completed'),events=[event(1),event(2,'completed')])
        self.assertEqual(m['stage'],'terminal_observed');self.assertTrue(m['seen_running'])
        self.assertEqual(m['job_key'],'native1');self.assertFalse(m['end_execution_verified'])
    def test_snapshot_finish_alone_never_completes(self):
        m=self.reduce(job=job('completed'));self.assertFalse(m['seen_running']);self.assertIsNone(m['terminal'])
    def test_matching_name_without_key_cannot_bind(self):
        m=self.reduce(job=job(key=None));self.assertFalse(m['seen_running'])
    def test_same_key_but_different_tag_is_not_ours(self):
        m=self.reduce(events=[event(1,tag='external'),event(2,'completed',tag='external')])
        self.assertFalse(m['seen_running']);self.assertIsNone(m['terminal'])
    def test_other_task_or_changed_key_requires_review(self):
        for e in (event(2,key='other'),event(2,tag='other')):
            with self.subTest(e=e):
                m=self.reduce(events=[event(1),e,event(3,'completed')])
                self.assertEqual(m['stage'],'review');self.assertIsNone(m['terminal'])
    def test_restart_session_and_history_gap_never_bridge_old_start(self):
        m=self.reduce(job=job())
        for change in ({'epoch':'process2'},{'gaps':1},{'generation':'g2'},{'device_id':'other'}):
            o=observation(job=job('completed'));o.update(change)
            n=reduce_local_task(m,o,'oq_ours');self.assertEqual(n['stage'],'review');self.assertIsNone(n['terminal'])
    def test_offline_snapshot_does_not_confirm_terminal_readiness(self):
        o=observation(events=[event(1),event(2,'completed')]);o['fresh']=False
        m=reduce_local_task(None,o,'oq_ours');self.assertEqual(m['stage'],'terminal_waiting_snapshot')
    def test_busy_snapshot_does_not_confirm_terminal_readiness(self):
        o=observation(job=job('completed'),events=[event(1),event(2,'completed')]);o['device_state']='busy'
        m=reduce_local_task(None,o,'oq_ours');self.assertEqual(m['stage'],'terminal_waiting_idle')
    def test_pause_and_refill_keep_same_attempt(self):
        m=self.reduce(events=[event(1),event(2,'paused'),event(3),event(4,'completed')])
        self.assertEqual(m['stage'],'terminal_observed')
    def test_replayed_events_and_repeated_poll_do_not_invent_transitions(self):
        o=observation(events=[event(1),event(2,'completed')]);m=reduce_local_task(None,o,'oq_ours')
        self.assertEqual(reduce_local_task(m,o,'oq_ours'),m)
    def test_failed_and_cancelled_are_not_completed(self):
        for status in ('failed','cancelled'):
            m=self.reduce(events=[event(1),event(2,status)])
            self.assertEqual(m['terminal'],status)
    def test_untrusted_event_cannot_bind(self):
        e=event(1);e['source']='reconciled'
        m=self.reduce(events=[e,event(2,'completed')]);self.assertFalse(m['seen_running'])

    def test_unconsumed_history_eviction_requires_review(self):
        m=self.reduce(events=[event(1)])
        o=observation(events=[event(3,'completed')],history_floor=3)
        o['sequence']=3
        n=reduce_local_task(m,o,'oq_ours')
        self.assertEqual(n['stage'],'review');self.assertIsNone(n['terminal'])
    def test_consumed_history_eviction_does_not_create_false_gap(self):
        m=self.reduce(events=[event(1)])
        o=observation(events=[event(2,'completed')],history_floor=2);o['sequence']=2
        self.assertEqual(reduce_local_task(m,o,'oq_ours')['terminal'],'completed')
    def test_backlog_does_not_certify_snapshot_or_terminal_readiness(self):
        o=observation(events=[event(1),event(2,'completed')],history_complete=False,job=job('printing',tag='foreign'))
        m=reduce_local_task(None,o,'oq_ours')
        self.assertEqual(m['stage'],'terminal_waiting_history')
    def test_new_attempt_can_ignore_previous_connection_history_before_start(self):
        old=event(1,tag='previous');old['generation']='old'
        m=self.reduce(events=[old,event(2),event(3,'completed')])
        self.assertEqual(m['terminal'],'completed')

class LocalAdapterTests(unittest.TestCase):
    def setUp(self):
        self.host=command_fixtures.CommandHost();self.now=100.
        self.api=OpenBambooCommands(self.host,clock=lambda:self.now)
        self.binding=dict(submission_scope='scope1',device_id='a1')
        self.api.snapshot()
    def tearDown(self):self.api.close()
    def emit(self,device,state,seq,key='native1'):
        e=self.host.event(device=device,cursor='e'+str(seq))
        e['data'].update(connection_generation='g1',job=job(state,key=key))
        e['data']['secret']='must not be retained'
        return e
    def test_short_job_events_survive_even_when_snapshot_already_idle(self):
        self.host.event_batches=[dict(next_cursor='e3',has_more=False,events=[self.emit('a1','printing',2),self.emit('a1','completed',3)])]
        self.now+=1;o=self.api.observe_printer_task(self.binding)
        m=reduce_local_task(None,o,'oq_ours');self.assertEqual(m['terminal'],'completed')
        self.assertNotIn('secret',str(o));self.assertNotIn('must not be retained',str(o))
        self.assertFalse(any(r['op'] in ('command.get','job.get','command.submit') for r in self.host.requests))
    def test_two_printers_same_job_key_are_kept_separate(self):
        self.host.event_batches=[dict(next_cursor='e4',has_more=False,events=[self.emit('a1','printing',2),self.emit('p1','completed',3)])]
        self.now+=1;o=self.api.observe_printer_task(self.binding)
        m=reduce_local_task(None,o,'oq_ours');self.assertTrue(m['seen_running']);self.assertIsNone(m['terminal'])
    def test_provider_restart_changes_observation_epoch(self):
        first=self.api.observe_printer_task(self.binding)['epoch']
        self.host.instance='new-instance';self.now+=1
        self.assertNotEqual(first,self.api.observe_printer_task(self.binding)['epoch'])

class LocalEngineTests(unittest.TestCase):
    setUp=command_fixtures.StandardEngineTests.setUp
    tearDown=command_fixtures.StandardEngineTests.tearDown
    service=command_fixtures.StandardEngineTests.service
    add=command_fixtures.StandardEngineTests.add
    begin=command_fixtures.StandardEngineTests.begin
    standard=command_fixtures.StandardEngineTests.standard
    def test_local_completed_evidence_does_not_bypass_native_gate(self):
        a=self.standard()
        self.transport.observe_printer_task=lambda b:observation(job=job('completed',tag=a['tag']),events=[event(1,tag=a['tag']),event(2,'completed',tag=a['tag'])])
        self.s.tick()
        self.assertEqual(a['local_monitor']['terminal'],'completed')
        self.assertIsNotNone(self.s.data['active']);self.assertEqual(len(self.transport.requests),1)
    def test_local_observation_is_saved_even_if_native_receipt_lookup_fails(self):
        a=self.standard()
        self.transport.observe_printer_task=lambda b:observation(job=job(tag=a['tag']))
        def fail(b):raise RuntimeError('receipt unavailable')
        self.transport.observe_submission=fail;self.s.tick()
        self.assertTrue(a['local_monitor']['seen_running'])
        self.assertEqual(len(self.transport.requests),1)

    def local_print(self):
        a=self.standard();d=self.transport.device
        d['observed_job']=job(tag=a['tag']);d['telemetry']['mc_percent']=72
        self.transport.observe_printer_task=lambda b:observation(device='fixture-a1',job=job(tag=a['tag']))
        return a
    def test_local_running_prevents_false_start_timeout_without_native_identity(self):
        a=self.local_print();self.s.tick();self.now+=self.s.STANDARD_START_TIMEOUT+1;self.s.tick()
        self.assertTrue(self.s.data['running']);self.assertEqual(self.s.data['phase'],'monitoring')
        self.assertEqual(self.s.data['reason'],'');self.assertFalse(a.get('seen_running'))
        self.assertFalse(a.get('identity'));self.assertEqual(self.s.job(a['job_id'])['status'],'打印中')
        self.assertEqual(len(self.transport.requests),1)
    def test_local_pause_is_not_waiting_for_start(self):
        a=self.local_print();self.transport.device['observed_job']=job('paused',tag=a['tag'])
        self.transport.device['telemetry']['gcode_state']='PAUSE'
        self.transport.observe_printer_task=lambda b:observation(device='fixture-a1',job=job('paused',tag=a['tag']))
        self.s.tick();self.assertIn('暂停',self.s.data['reason']);self.assertTrue(self.s.data['running'])
    def test_foreign_snapshot_does_not_remove_start_timeout(self):
        a=self.local_print();self.transport.device['observed_job']=job(tag='foreign')
        self.s.tick();self.now+=self.s.STANDARD_START_TIMEOUT+1;self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertEqual(len(self.transport.requests),1)

if __name__=='__main__':unittest.main()
