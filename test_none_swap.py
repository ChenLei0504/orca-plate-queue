"""No-auto-feed contract tests; fake hosts and local archives only."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from open_bamboo_commands import OpenBambooCommands
from open_bamboo_api import QueueApiError
from swap_support import inspect_swap_file, inspect_user_swap_file
from test_stage3_commands import CommandHost
from queue_domain import validate_print_settings
import test_engine as fixtures


def archive(path, gcode=b':G1 Y-2 F20000\nM104 S210\nG1 E3\nM99999\n', model='Bambu Lab A1'):
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('Metadata/plate_1.gcode',gcode)
        z.writestr('Metadata/project_settings.config',json.dumps(dict(printer_model=model,nozzle_diameter=['0.4'])))
    return path


class NoneContractTests(unittest.TestCase):
    def setUp(self):
        self.host=CommandHost();self.host.printers['a1']['command_support']['supply_modes'].append('none')
        self.api=OpenBambooCommands(self.host)
        self.request=dict(action='submit',submission_scope='scope1',request_id='q_none1234567890',device_id='a1',
            supply='none',task_role='swap',no_auto_feed_confirmed_sha256='a'*64,
            path='C:/测试/swap.3mf',sha256='a'*64,plate=1,tag='oq_swap',use_ams=False,
            ams_mapping=[],ams_mapping_info=[],options=dict(bed_leveling=False,flow_calibration=False,timelapse=False))
    def tearDown(self):self.api.close();self.assertFalse(self.host.buffers)
    def test_exact_none_payload_has_no_mapping_or_confirmation_flag(self):
        self.api.command(self.request);payload=self.host.submits[0]['command']['payload']
        self.assertEqual(payload['supply'],'none');self.assertEqual(payload['materials'],[])
        self.assertEqual(payload['options'],self.request['options'])
        self.assertEqual(set(payload),{'file','task_tag','supply','materials','options'})
        self.assertEqual(payload['file']['path'],self.request['path'])
    def test_removed_capability_rejects_before_submit(self):
        self.api.snapshot();self.host.printers['a1']['command_support']['supply_modes'].remove('none')
        with self.assertRaises(QueueApiError):self.api.command(self.request)
        self.assertFalse(self.host.submits)
    def test_missing_or_stale_confirmation_rejects(self):
        for confirmation in (None,'b'*64,True):
            with self.subTest(confirmation=confirmation):
                self.request['no_auto_feed_confirmed_sha256']=confirmation
                with self.assertRaises(ValueError):self.api.command(self.request)
        self.assertFalse(self.host.submits)
    def test_no_extraneous_settings_accepted(self):
        for change in (dict(ams_mapping=[-1]),dict(ams_mapping_info=[{}]),dict(use_ams=True),dict(task_role='model'),dict(options=dict(bed_leveling=True,flow_calibration=False,timelapse=False))):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):self.api.command(dict(self.request,**change))
        self.assertFalse(self.host.submits)
    def test_none_not_inferred_from_empty_mapping(self):
        self.request.pop('supply')
        with self.assertRaises(ValueError):self.api.command(self.request)
        self.assertFalse(self.host.submits)
    def test_p1s_cannot_receive_a1_swap(self):
        self.host.printers['a1']['model']='P1S'
        with self.assertRaises(ValueError):self.api.command(self.request)
        self.assertFalse(self.host.submits)


class NoneArchiveTests(unittest.TestCase):
    def test_no_content_allowlist_and_bytes_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            path=archive(Path(folder)/'swap.3mf');original=path.read_bytes()
            info=inspect_user_swap_file(str(path))
            self.assertFalse(info['motion_only']);self.assertEqual(info['sha256'],hashlib.sha256(original).hexdigest())
            self.assertEqual(path.read_bytes(),original)
            with self.assertRaisesRegex(ValueError,'换盘标记'):inspect_swap_file(str(path))
    def test_corrupt_crc_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path=archive(Path(folder)/'swap.3mf');path.write_bytes(path.read_bytes().replace(b'G1 E3',b'G1 E4'))
            with self.assertRaises(zipfile.BadZipFile):inspect_user_swap_file(str(path))
    def test_nozzle_mismatch_and_missing_entry_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path=archive(Path(folder)/'swap.3mf')
            with self.assertRaises(ValueError):inspect_user_swap_file(str(path),.6)
            with zipfile.ZipFile(path,'w') as z:z.writestr('other.gcode','G28')
            with self.assertRaises(ValueError):inspect_user_swap_file(str(path))


class NoneEngineTests(unittest.TestCase):
    setUp=fixtures.EngineTest.setUp
    tearDown=fixtures.EngineTest.tearDown
    service=fixtures.EngineTest.service
    def configure(self):
        source=archive(self.root/'user-swap.3mf')
        asset=self.s.freeze(inspect_user_swap_file(str(source)))
        settings=dict(device_id='fixture-a1',source='none',mapping={},options=dict(bed_leveling=False,flow_calibration=False,timelapse=False))
        asset.update(no_auto_feed=True,no_auto_feed_confirmed_sha256=asset['sha256'],enabled=True,settings=settings)
        self.s.data.update(a1_swap=asset,running=True,phase='between',auto_after_swap=True,dirty_plate=True)
        self.transport.value.update(standard_api=True,submission_scope='scope1')
        self.transport.device.update(command_kinds=['print','stop'],supply_modes=['none'],connection_generation='g1',standard_job_id='',standard_state='idle')
        return asset
    def test_swap_dispatch_and_only_matched_terminal_allows_next_step(self):
        asset=self.configure();self.s._dispatch(self.transport.snapshot(),swap=True)
        r=self.transport.requests[0];self.assertEqual(r['supply'],'none');self.assertEqual(r['ams_mapping'],[])
        self.assertEqual(r['ams_mapping_info'],[]);self.assertEqual(r['no_auto_feed_confirmed_sha256'],asset['sha256'])
        self.assertEqual(Path(r['path']).read_bytes(),Path(asset['source_path']).read_bytes())
        a=self.s.data['active'];self.assertEqual(a['kind'],'swap')
        observed=dict(receipt=dict(state='succeeded',dispatch='confirmed'),job=dict(job_id='swap1',state='printing',terminal=None))
        self.transport.observe_submission=lambda binding:copy.deepcopy(observed)
        self.transport.device.update(standard_job_id='swap1');self.transport.device['telemetry'].update(gcode_state='RUNNING',subtask_name=a['tag'])
        self.s.tick();self.assertTrue(a['seen_running']);self.assertTrue(self.s.data['dirty_plate'])
        self.transport.device['telemetry']['gcode_state']='FINISH';self.s.tick()
        self.assertIsNotNone(self.s.data['active']);self.assertTrue(self.s.data['running'])
        observed['job'].update(state='completed',terminal=dict(state='completed',source='printer_report',correlation='matched',quiescent=True,error_code=0,connection_generation='g1',observed_at='2026-11-24T15:00:00Z'))
        self.s.tick()
        self.assertIsNone(self.s.data['active']);self.assertFalse(self.s.data['dirty_plate']);self.assertEqual(self.s.data['phase'],'ready')
        self.assertEqual(len(self.transport.requests),1)
    def test_changed_file_or_confirmation_never_dispatches(self):
        asset=self.configure();asset['no_auto_feed_confirmed_sha256']='b'*64
        with self.assertRaises(ValueError):self.s._dispatch(self.transport.snapshot(),swap=True)
        asset['no_auto_feed_confirmed_sha256']=asset['sha256'];Path(asset['path']).write_bytes(b'changed')
        with self.assertRaises(ValueError):self.s._dispatch(self.transport.snapshot(),swap=True)
        self.assertFalse(self.transport.requests)
    def test_legacy_cannot_reinterpret_none_as_external(self):
        asset=self.configure();self.transport.value['standard_api']=False
        with self.assertRaisesRegex(ValueError,'不支持'):validate_print_settings(asset,asset['settings'],self.transport.snapshot(),'fixture-a1')
        self.assertFalse(self.transport.requests)
    def test_options_cannot_be_reenabled_in_saved_none_settings(self):
        asset=self.configure();asset['settings']['options']['bed_leveling']=True
        with self.assertRaises(ValueError):self.s._dispatch(self.transport.snapshot(),swap=True)
        self.assertFalse(self.transport.requests)


if __name__=='__main__':unittest.main()
