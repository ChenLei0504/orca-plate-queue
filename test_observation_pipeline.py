"""Real queue/normalizer/adapter chain over a fake C host; no printer calls."""
import copy
import unittest
import test_engine as engine_fixtures
import test_stage3_commands as command_fixtures
from open_bamboo_commands import OpenBambooCommands
from printer_connection import PrinterConnection
from queue_fleet import FleetConnection
from queue_domain import blank_print_settings
from local_task_monitor import local_task_matches


class ObservationPipelineTests(unittest.TestCase):
    service=engine_fixtures.EngineTest.service
    def setUp(self):
        engine_fixtures.EngineTest.setUp(self)
        self.host=command_fixtures.CommandHost()
        self.api=OpenBambooCommands(self.host,clock=lambda:self.now)
        self.provider=PrinterConnection(None,provider=self.api)
        self.s.connection=FleetConnection(self.provider)
        self.s.data.update(device_id='a1',plate_mode='manual')
        original=self.inspect
        def inspect(path):
            info=original(path)
            info.update(filament_count=1,filaments=[dict(id='1',type='PETG',nozzle='.4',color='#FAFAFAFF',profile_id='GFG99')])
            return info
        self.s.inspect_model=inspect
        path=self.root/'pipeline.3mf';path.write_bytes(b'fixture')
        asset=self.s.freeze(inspect(path));settings=blank_print_settings('a1');settings['mapping']={'1':'ams/0/tray/3'}
        asset.update(id='pipeline',status='等待',settings=settings)
        self.s.commit(lambda:self.s.data['jobs'].append(asset))
        self.s.start(self.provider.snapshot(),True);self.s.tick()
        self.a=self.s.data['active'];self.set_state('printing')
    def tearDown(self):
        self.api.close();engine_fixtures.EngineTest.tearDown(self)
    def set_state(self,state,tag=None,key='printer-job'):
        self.host.printers['a1'].update(state='idle' if state=='completed' else 'busy',job=dict(
            job_key=key,task_tag=tag or self.a['tag'],state=state,progress_percent=17))
        self.api.refresh();self.now+=1
    def device(self):return next(d for d in self.provider.snapshot()['devices'] if d['id']=='a1')

    def test_actual_adapter_normalizer_fleet_and_queue_preserve_identity(self):
        self.s.tick();d=self.device()
        self.assertEqual(d['observed_job']['job_key'],'printer-job')
        self.assertTrue(local_task_matches(self.a,d));self.assertEqual(d['telemetry']['mc_percent'],17)
        self.assertEqual(d['standard_job_id'],'');self.assertFalse(self.a.get('identity'))
        self.now+=self.s.STANDARD_START_TIMEOUT+10;self.s.tick()
        self.assertTrue(self.s.data['running']);self.assertEqual(self.s.data['reason'],'')
        self.assertEqual(self.s.job('pipeline')['status'],'打印中');self.assertEqual(len(self.host.submits),1)

    def test_expired_finish_timer_does_not_repause_explicit_live_resume(self):
        self.s.tick();self.a['standard_wait_since']=self.now-1000
        self.s.data.update(running=False,phase='recovery',reason='old timeout')
        self.s.resume_monitor(self.provider.snapshot());self.s.tick()
        self.assertTrue(self.s.data['running']);self.assertNotIn('standard_wait_since',self.a)
        self.assertTrue(local_task_matches(self.a,self.device()));self.assertEqual(len(self.host.submits),1)

    def test_restarting_observation_requires_explicit_same_task_reattachment(self):
        self.s.tick();old_epoch=self.a['local_monitor']['epoch']
        self.host.instance='restarted-host';self.now+=2;self.api.refresh()
        self.s.tick();self.assertEqual(self.a['local_monitor']['stage'],'review')
        self.s.data.update(running=False,phase='recovery')
        self.s.resume_monitor(self.provider.snapshot())
        self.assertNotEqual(self.a['local_monitor']['epoch'],old_epoch)
        self.assertTrue(local_task_matches(self.a,self.device()));self.assertTrue(self.s.data['running'])
        self.assertFalse(self.a['local_monitor']['end_execution_verified'])
        self.assertEqual(len(self.host.submits),1)

    def test_foreign_job_never_rebases_and_active_error_does_not_say_idle(self):
        self.s.tick();old_key=self.a['local_monitor']['job_key']
        self.set_state('printing',tag='another-task',key='foreign-job');self.s.tick()
        self.now+=self.s.STANDARD_FINISH_TIMEOUT+10;self.s.tick()
        self.assertFalse(self.s.data['running']);self.assertIn('设备正在打印',self.s.data['reason'])
        self.assertNotIn('设备已结束或空闲',self.s.data['reason'])
        self.s.resume_monitor(self.provider.snapshot())
        self.assertEqual(self.a['local_monitor']['job_key'],old_key)
        self.assertFalse(local_task_matches(self.a,self.device()));self.assertEqual(len(self.host.submits),1)

    def test_old_completed_snapshot_cannot_manufacture_new_started_history(self):
        self.set_state('completed');self.s.data.update(running=False,phase='recovery')
        self.s.resume_monitor(self.provider.snapshot())
        self.assertFalse((self.a.get('local_monitor') or {}).get('seen_running'))
        self.assertIsNotNone(self.s.data['active']);self.assertEqual(len(self.host.submits),1)

    def test_completed_local_job_remains_unverified_after_full_chain(self):
        self.s.tick();self.set_state('completed');self.s.tick()
        self.assertEqual(self.a['local_monitor']['terminal'],'completed')
        self.assertFalse(self.a['local_monitor']['end_execution_verified'])
        self.assertIsNotNone(self.s.data['active']);self.assertEqual(len(self.host.submits),1)

    def test_normalizer_whitelists_and_rejects_malformed_observed_jobs(self):
        raw=self.api.snapshot();original=self.api.snapshot
        try:
            row=next(d for d in raw['devices'] if d['id']=='a1')
            row['observed_job']['untrusted']='do not propagate'
            self.api.snapshot=lambda:copy.deepcopy(raw)
            self.assertNotIn('untrusted',self.device()['observed_job'])
            for value in ([],dict(job_key=123),dict(job_key='x'*129),dict(task_tag='x'*257)):
                row['observed_job']=value
                self.assertFalse(self.provider.snapshot()['available'])
        finally:self.api.snapshot=original

if __name__=='__main__':unittest.main()
