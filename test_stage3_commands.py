"""Published stage3 shapes, fake C allocator only. No printer/network access."""
import copy
import unittest
from unittest.mock import patch
from test_open_bamboo_api import Host
from open_bamboo_commands import OpenBambooCommands
from open_bamboo_api import QueueApiError
from printer_connection import PrinterConnection
import test_engine as fixtures


class CommandHost(Host):
    def __init__(self):
        super().__init__()
        self.scope='scope1';self.receipts={};self.jobs={};self.submits=[]
        for row in self.printers.values():
            row.update(nozzle_diameter=.4,state='idle',job=None,command_support=dict(
                command_kinds=['print','pause','resume','stop'],supply_modes=['ams','external'],
                print_options=['bed_leveling','flow_calibration','timelapse']))
            row['slots'][0]['present']=True
    def result(self,r):
        op=r['op'];p=r.get('params',{})
        if op=='capabilities':
            v=super().result(r)
            v.update(operations=sorted(OpenBambooCommands.OPS),command_protocol_revision='stage3-draft-1',
                command_kinds=['print','pause','resume','stop'],submission=dict(scope=self.scope,
                idempotency='durable_at_most_once_dispatch',receipt_retention='until_explicit_store_reset',
                max_retained_keys=4096,max_pending_per_device=1))
            return v
        if op=='command.submit':
            self.submits.append(copy.deepcopy(p));cmd=p['command'];key=p['idempotency_key']
            jid=cmd.get('expected_job_id','job-'+key)
            self.receipts[key]=dict(submission_scope=p['submission_scope'],idempotency_key=key,device_id=cmd['device_id'],
                kind=cmd['kind'],command_id='command-'+key,job_id=jid,state='succeeded',dispatch='confirmed')
            if cmd['kind']=='print':
                self.jobs[jid]=dict(job_id=jid,device_id=cmd['device_id'],task_tag=cmd['payload']['task_tag'],state='printing',terminal=None)
            return self.receipts[key]
        if op=='command.get':return copy.deepcopy(self.receipts[p['idempotency_key']])
        if op=='job.get':return dict(submission_scope=self.scope,job=copy.deepcopy(self.jobs[p['job_id']]))
        return super().result(r)


class CommandApiTests(unittest.TestCase):
    def setUp(self):
        self.host=CommandHost();self.api=OpenBambooCommands(self.host)
        self.request=dict(action='submit',submission_scope='scope1',request_id='q_0123456789012345',device_id='a1',
            path='C:/测试/plate.gcode.3mf',sha256='a'*64,plate=5,tag='oq_test',use_ams=True,
            ams_mapping=[3],ams_mapping_info=[dict(ams=3,filamentType='PETG',filamentId='GFG99',sourceColor='FAFAFAFF',targetColor='FAFAFAFF')],
            options=dict(bed_leveling=True,flow_calibration=False,timelapse=False))
    def tearDown(self):self.api.close();self.assertFalse(self.host.buffers)
    def test_published_capabilities_and_nozzle_normalize(self):
        raw=PrinterConnection(None,provider=self.api).snapshot()
        self.assertTrue(raw['can_submit']);self.assertTrue(raw['standard_api'])
        self.assertEqual(raw['submission_scope'],'scope1')
        self.assertEqual(raw['devices'][0]['slots'][0]['id'],'ams/0/tray/3')
        self.assertEqual(raw['devices'][0]['nozzle'],.4)
    def test_material_source_one_is_native_zero_based(self):
        self.api.command(self.request);p=self.host.submits[0]
        self.assertEqual(p['idempotency_key'],self.request['request_id'])
        m=p['command']['payload']['materials'][0]
        self.assertEqual(m['source_filament_id'],'0');self.assertEqual(m['slot_id'],'ams-0-slot-3')
        self.assertEqual(m['profile_id'],'GFG99');self.assertEqual(m['source_color'],'#FAFAFAFF')
        self.assertEqual(p['command']['payload']['file']['plate_index'],5)
    def test_scope_change_prevents_submission(self):
        self.host.scope='scope2'
        with self.assertRaises(QueueApiError):self.api.command(self.request)
        self.assertFalse(self.host.submits)
    def test_absent_command_capability_never_sends(self):
        self.host.printers['a1']['command_support']['command_kinds']=[]
        with self.assertRaises(QueueApiError):self.api.command(self.request)
        self.assertFalse(self.host.submits)
    def test_motion_only_and_skip_rejected_before_submit(self):
        self.request.update(use_ams=False,ams_mapping=[-1],ams_mapping_info=[dict(ams=-1,filamentType='')])
        with self.assertRaises(QueueApiError):self.api.command(self.request)
        with self.assertRaises(QueueApiError):self.api.command(dict(action='skip'))
        self.assertFalse(self.host.submits)
    def test_changed_slot_presence_or_color_prevents_submit(self):
        for change in [dict(present=False),dict(present=None),dict(present=True,color='#000000')]:
            self.host.printers['a1']['slots'][0].update(change)
            with self.assertRaises(ValueError):self.api.command(self.request)
        self.assertFalse(self.host.submits)
    def test_uncertain_response_does_not_retry(self):
        def mutate(raw):
            return b'{}' if b'"op": "command.submit"' in raw else raw
        self.host.mutate=mutate
        with self.assertRaises(ValueError):self.api.command(self.request)
        self.assertEqual(len(self.host.submits),1)
        self.host.mutate=None
        binding=dict(submission_scope='scope1',request_id=self.request['request_id'],device_id='a1',tag='oq_test')
        self.assertEqual(self.api.observe_submission(binding)['receipt']['state'],'succeeded')
        self.assertEqual(len(self.host.submits),1)
    def test_restart_recovers_only_by_persisted_key(self):
        self.api.command(self.request);self.api.close();self.api=OpenBambooCommands(self.host)
        result=self.api.observe_submission(dict(submission_scope='scope1',request_id=self.request['request_id'],device_id='a1',tag='oq_test'))
        self.assertIsNone(result['job']['terminal']);self.assertEqual(len(self.host.submits),1)
    def test_receipt_cannot_bind_another_device(self):
        self.api.command(self.request)
        self.host.receipts[self.request['request_id']]['device_id']='p1'
        with self.assertRaises(ValueError):self.api.observe_submission(dict(submission_scope='scope1',request_id=self.request['request_id'],device_id='a1',tag='oq_test'))
    def test_control_requires_current_correlated_snapshot(self):
        req=dict(action='stop',submission_scope='scope1',request_id='q_control12345678',device_id='a1',expected_job_id='job1')
        with self.assertRaises(QueueApiError):self.api.command(req)
        self.assertFalse(self.host.submits)
        self.host.printers['a1'].update(state='busy',job=dict(job_id='job1',job_key='opaque',task_tag='oq_test',state='printing',progress_percent=1))
        self.api.command(req)
        self.assertEqual(self.host.submits[0]['command'],dict(kind='stop',device_id='a1',expected_job_id='job1'))
    def test_external_metadata_does_not_prove_loaded(self):
        self.host.printers['a1']['slots'].append(dict(slot_id='external',source='external',present=True,type='PETG',color='#FAFAFAFF'))
        raw=self.api.snapshot();self.assertIsNone(raw['devices'][0]['slots'][-1]['present'])
    def test_stage2_library_stays_readonly(self):
        self.api.close();self.host=Host();self.api=OpenBambooCommands(self.host)
        self.assertTrue(self.api.snapshot()['read_only'])
        with self.assertRaises(QueueApiError):self.api.command(self.request)
    @patch('queue_domain.STANDARD_SPARSE_PREVIEW', False)
    def test_sparse_mapping_can_be_disabled_for_legacy_preview(self):
        self.request['ams_mapping']=[-1,3]
        self.request['ams_mapping_info'].insert(0,dict(ams=-1,filamentType=''))
        with self.assertRaisesRegex(ValueError,'稀疏'):self.api.command(self.request)
        self.assertFalse(self.host.submits)

    def test_device_idle_is_preserved_separately_from_terminal_job(self):
        self.host.printers['a1'].update(state='idle',job=dict(job_id='native-job',state='completed',task_tag='tag'))
        raw=PrinterConnection(None,provider=self.api).snapshot()
        device=next(d for d in raw['devices'] if d['id']=='a1')
        self.assertEqual(device['standard_state'],'idle')
        self.assertEqual(device['telemetry']['gcode_state'],'FINISH')
        self.assertEqual(device['standard_job_id'],'native-job')

    def test_pr11_nullable_terminal_survives_observation(self):
        self.api.command(self.request)
        job=next(iter(self.host.jobs.values()))
        job.update(state='completed',terminal=dict(state='completed',error_code=None,
            source='printer_report',correlation='matched',quiescent=False,
            observed_at='2026-11-26T14:06:51Z',connection_generation='connection-1'))
        binding=dict(submission_scope='scope1',request_id=self.request['request_id'],device_id='a1',tag=self.request['tag'])
        result=self.api.observe_submission(binding)
        self.assertIsNone(result['job']['terminal']['error_code'])
        self.assertIs(result['job']['terminal']['quiescent'],False)
        self.assertEqual(len(self.host.submits),1)



class StandardEngineTests(unittest.TestCase):
    setUp=fixtures.EngineTest.setUp
    tearDown=fixtures.EngineTest.tearDown
    service=fixtures.EngineTest.service
    add=fixtures.EngineTest.add
    begin=fixtures.EngineTest.begin
    status=fixtures.EngineTest.status
    def standard(self):
        active=self.begin(2)
        active['standard_binding']=dict(submission_scope='scope1',device_id='fixture-a1',tag=active['tag'])
        self.transport.value.update(standard_api=True,submission_scope='scope1')
        self.transport.device.update(connection_generation='g1',standard_job_id='',standard_state='busy')
        self.transport.device['telemetry'].update(gcode_state='RUNNING',subtask_name=active['tag'])
        self.observed=dict(receipt=dict(state='succeeded',dispatch='confirmed'),job=dict(job_id='jid1',state='printing',terminal=None))
        self.transport.observe_submission=lambda binding:copy.deepcopy(self.observed)
        return active
    def terminal(self,**extra):
        self.observed['job'].update(state='completed',terminal=dict(state='completed',source='printer_report',correlation='matched',
            quiescent=True,connection_generation='g1',observed_at='2026-11-24T15:00:00Z',error_code=0,**extra))
        self.transport.device.update(standard_job_id='jid1',standard_state='idle')
        self.transport.device['telemetry']['gcode_state']='FINISH'
    def test_dispatch_ack_does_not_prove_start_or_finish(self):
        a=self.standard();self.s.tick()
        self.assertFalse(a['seen_running']);self.assertEqual(a['identity'],{})
        self.assertEqual(len(self.transport.requests),1)
        self.transport.device['telemetry']['gcode_state']='FINISH';self.s.tick()
        self.assertTrue(self.s.data['running'])
        self.now += self.s.STANDARD_START_TIMEOUT;self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertIn('超过十分钟',self.s.data['reason'])
    def test_only_matched_quiescent_terminal_can_finish(self):
        self.standard();self.terminal();self.s.tick()
        self.assertIsNone(self.s.data['active']);self.assertEqual(len(self.transport.requests),1)
    def test_untrusted_or_incomplete_terminal_never_finishes(self):
        for field,value in [('source','unknown'),('correlation','unverified'),('quiescent',False),('connection_generation','old'),('error_code',None),('error_code',False),('observed_at','bad')]:
            with self.subTest(field=field):
                # Fresh state for each variant without issuing additional jobs.
                if not self.s.data.get('active'):self.standard()
                self.terminal();self.observed['job']['terminal'][field]=value
                self.s.data['running']=True;self.s.tick()
                self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.transport.requests),1)
    def test_other_live_job_prevents_completion(self):
        self.standard();self.terminal();self.transport.device['standard_job_id']='foreign';self.s.tick()
        self.assertIsNotNone(self.s.data['active'])
    def test_scope_change_never_falls_back_to_legacy(self):
        self.standard();self.transport.value['submission_scope']='another';self.s.tick()
        self.assertEqual(len(self.transport.requests),1);self.assertIsNotNone(self.s.data['active'])
    def test_original_key_is_used_after_restart(self):
        a=self.standard();key=a['request_id'];self.s._save();self.s.close();self.s=self.service()
        calls=[]
        self.transport.observe_submission=lambda b:(calls.append(copy.deepcopy(b)) or copy.deepcopy(self.observed))
        self.s.resume_monitor(self.transport.snapshot())
        self.assertTrue(calls);self.assertTrue(all(b['request_id']==key for b in calls))
        self.assertEqual(len(self.transport.requests),1)
    def test_receipt_query_failure_does_not_submit(self):
        self.standard()
        def fail(binding):raise QueueApiError('not_found')
        self.transport.observe_submission=fail;self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertEqual(len(self.transport.requests),1)


    def test_shutdown_does_not_cancel_uncertain_standard_submit(self):
        self.standard();before=copy.deepcopy(self.transport.requests);self.s.close()
        self.assertEqual(self.transport.requests,before)
    def test_completion_journal_retains_standard_evidence(self):
        self.standard();self.terminal();self.s.tick()
        entry=next(j for j in reversed(self.s.data['journal']) if j['action']=='completion')
        self.assertEqual(entry['standard_observation']['job']['job_id'],'jid1')
        self.assertEqual(entry['standard_observation']['job']['terminal']['source'],'printer_report')
    def test_manual_queue_uses_c_api_and_persists_key_before_dispatch(self):
        host=CommandHost();api=OpenBambooCommands(host);provider=PrinterConnection(None,provider=api)
        self.s.connection=provider;self.s.data.update(device_id='a1',plate_mode='manual')
        original=self.inspect
        def inspect(path):
            info=original(path);info.update(filament_count=1,filaments=[dict(id='1',type='PETG',nozzle='.4',color='#FAFAFAFF',profile_id='GFG99')]);return info
        self.s.inspect_model=inspect
        source=self.root/'standard.3mf';source.write_bytes(b'fixture')
        job=self.s.freeze(inspect(source));settings=fixtures.blank_print_settings('a1');settings['mapping']={'1':'ams/0/tray/3'}
        job.update(id='standard1',status='等待',settings=settings);self.s.commit(lambda:self.s.data['jobs'].append(job))
        result=host.result
        def assert_saved(request):
            if request['op']=='command.submit':
                active=self.s.snapshot()['active'];params=request['params']
                self.assertEqual(active['request_id'],params['idempotency_key'])
                self.assertEqual(active['standard_binding']['submission_scope'],params['submission_scope'])
                self.assertEqual(self.s.data['journal'][-1]['request_id'],active['request_id'])
            return result(request)
        host.result=assert_saved
        try:
            self.s.start(provider.snapshot(),True);self.s.tick()
            self.assertEqual(len(host.submits),1)
            a=self.s.data['active'];self.assertIn('standard_binding',a)
            # The released host shape: acknowledgement says printing, but
            # printer snapshots have no correlated job id or terminal proof.
            host.printers['a1'].update(state='busy',job=dict(job_key='opaque',task_tag=a['tag'],state='printing',progress_percent=1))
            api.refresh();self.s.tick()
            self.assertFalse(a['seen_running']);self.assertEqual(len(host.submits),1)
            self.s.close();self.assertEqual(len(host.submits),1)
        finally:api.close()
    @patch('queue_domain.STANDARD_SPARSE_PREVIEW', False)
    def test_sparse_material_ids_rejected_when_compatibility_disabled(self):
        self.add();self.transport.value.update(standard_api=True,submission_scope='scope1')
        self.transport.device.update(command_kinds=['print'],supply_modes=['ams'])
        with self.assertRaisesRegex(ValueError,'稀疏'):
            self.s.preflight(self.transport.snapshot())
        self.assertFalse(self.transport.requests);self.assertIsNone(self.s.data['active'])


if __name__=='__main__':unittest.main()
