"""Exercise the actual standard release builder and its cloud artifact contract."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from ci.publish_orcacloud import validate_wheel
from tools.build_standard_release import build_release
from release_info import QUEUE_VERSION, QUEUE_BUILD_ID


class StandardReleaseTests(unittest.TestCase):
    def test_offline_release_preserves_promoted_features_and_source(self):
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'release'
            wheel=build_release(output=output)
            validate_wheel(wheel.read_bytes(),QUEUE_VERSION)
            manifest=json.loads((output/'manifest.json').read_text(encoding='utf8'))
            self.assertEqual(manifest['release_channel'],'stable')
            self.assertFalse(manifest['connection_installer'])
            self.assertFalse(manifest['publicly_published'])
            for name,digest in manifest['files'].items():
                self.assertEqual(hashlib.sha256((output/name).read_bytes()).hexdigest(),digest)
            with zipfile.ZipFile(wheel) as z:
                self.assertIsNone(z.testzip())
                self.assertIn('STANDARD_SPARSE_PREVIEW = True',z.read('orca_plate_queue/queue_domain.py').decode())
                page=z.read('orca_plate_queue/plugin_page.html').decode()
                self.assertIn('class="version">'+QUEUE_VERSION+'</span>',page)
                self.assertIn(QUEUE_BUILD_ID,page)
                self.assertNotIn('Integration preview',page)
                self.assertIn('has_queue_owned_completion',z.read('orca_plate_queue/completion_policy.py').decode())
            with zipfile.ZipFile(output/('source-'+QUEUE_VERSION+'.zip')) as z:
                self.assertIsNone(z.testzip())
                for name in ('completion_policy.py','local_task_monitor.py','open_bamboo_commands.py',
                             'tools/build_standard_release.py','docs/releases/v'+QUEUE_VERSION+'.md'):
                    self.assertIn('orca-queue/'+name,z.namelist())
            before=wheel.read_bytes()
            with self.assertRaisesRegex(ValueError,'never overwritten'):
                build_release(output=output)
            self.assertEqual(before,wheel.read_bytes())


if __name__=='__main__':unittest.main()
