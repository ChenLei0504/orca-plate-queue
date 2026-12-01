import copy
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from open_bamboo_commands import OpenBambooCommands
from queue_domain import validate_standard_material_indices, validate_print_settings, blank_print_settings
import test_stage3_commands as fixtures
from tools.build_stage3_preview import build_preview


class SparsePreviewTests(unittest.TestCase):
    def setUp(self):
        self.host=fixtures.CommandHost();self.api=OpenBambooCommands(self.host)
        seed=fixtures.CommandApiTests();seed.setUp()
        self.request=copy.deepcopy(seed.request);seed.tearDown()
        self.feature=patch('queue_domain.STANDARD_SPARSE_PREVIEW', True);self.feature.start()

    def tearDown(self):
        self.feature.stop();self.api.close();self.assertFalse(self.host.buffers)

    def sparse(self, count=10):
        row=self.request['ams_mapping_info'][0]
        self.request['ams_mapping']=[-1]*count;self.request['ams_mapping'][8]=3
        self.request['ams_mapping_info']=[dict(ams=-1,filamentType='',filamentId='',targetColor='') for _ in range(count)]
        self.request['ams_mapping_info'][8]=copy.deepcopy(row)

    def test_source_nine_with_unused_tenth_preserves_source_and_ams_four(self):
        self.sparse();original=copy.deepcopy(self.request);self.api.command(self.request)
        command=self.host.submits[0]['command']['payload']
        self.assertEqual(len(command['materials']),1)
        self.assertEqual(command['materials'][0]['source_filament_id'],'8')
        self.assertEqual(command['materials'][0]['slot_id'],'ams-0-slot-3')
        self.assertEqual(command['file']['path'],original['path']);self.assertEqual(command['file']['sha256'],original['sha256'])
        self.assertEqual(self.request,original)

    def test_source_nine_without_tail_is_also_not_renumbered(self):
        self.sparse(9);self.api.command(self.request)
        self.assertEqual(self.host.submits[0]['command']['payload']['materials'][0]['source_filament_id'],'8')

    def test_sparse_external_is_explicit_and_not_a_hole(self):
        self.sparse();self.request['use_ams']=False;self.request['ams_mapping'][8]=-1;self.request['ams_mapping_info'][8]['ams']=-1
        self.host.printers['a1']['slots'].append(dict(slot_id='external',source='external',present=True,type='PETG',color='#FAFAFAFF'))
        self.api.command(self.request);p=self.host.submits[0]['command']['payload']
        self.assertEqual(p['supply'],'external');self.assertEqual(len(p['materials']),1)
        self.assertEqual(p['materials'][0]['slot_id'],'external');self.assertEqual(p['materials'][0]['source_filament_id'],'8')

    def test_unused_row_cannot_hide_selected_slot_or_material_metadata(self):
        self.sparse();base=copy.deepcopy(self.request)
        for row in (dict(ams=3,filamentType=''),dict(ams=-1,filamentType='',sourceColor='FFFFFF'),dict(ams=-1,filamentType='',filamentId='GFG99')):
            self.request=copy.deepcopy(base);self.request['ams_mapping'][0]=row['ams'];self.request['ams_mapping_info'][0]=row
            with self.subTest(row=row),self.assertRaises(ValueError):self.api.command(self.request)
        self.assertFalse(self.host.submits)

    def test_sparse_selected_empty_slot_is_still_rejected(self):
        self.sparse();self.host.printers['a1']['slots'][0]['present']=False
        with self.assertRaises(ValueError):self.api.command(self.request)
        self.assertFalse(self.host.submits)

    def test_invalid_source_tables_rejected(self):
        for ids,count in [(['0'],10),(['09'],10),(['9','9'],10),(['11'],10),(['9'],True),(['9'],129),([],10),(['1.0'],10)]:
            with self.subTest(ids=ids,count=count),self.assertRaises(ValueError):validate_standard_material_indices(ids,count)

    def test_preflight_accepts_used_nine_without_requiring_unused_slots(self):
        connection=self.api.snapshot();settings=blank_print_settings('a1');settings['mapping']={'9':'ams/0/tray/3'}
        asset=dict(printer='N2S',nozzle='.4',filament_count=10,filaments=[dict(id='9',type='PETG',nozzle='.4',color='#FAFAFA',profile_id='GFG99')])
        result=validate_print_settings(asset,settings,connection,'a1')
        self.assertEqual(result['mapping'],{'9':'ams/0/tray/3'})
        self.assertFalse(self.host.submits)

    def test_packaging_opt_in_is_explicit_and_does_not_change_source_default(self):
        root=Path(__file__).resolve().parent;before=(root/'queue_domain.py').read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            for enabled in (False,True):
                wheel=build_preview(root,Path(folder)/str(enabled),'0.7.18a6','20261127.5',sparse_materials=enabled)
                with zipfile.ZipFile(wheel) as z:
                    self.assertIn('STANDARD_SPARSE_PREVIEW = '+str(enabled),z.read('orca_plate_queue/queue_domain.py').decode())
                    self.assertEqual('耗材映射兼容验证' in z.read('orca_plate_queue/plugin_page.html').decode(),enabled)
        self.assertEqual(before,(root/'queue_domain.py').read_bytes())

if __name__=='__main__':unittest.main()
