"""Offline preview packaging: identity, source preservation and overwrite protection."""
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import build_public_release as release
from tools.build_stage3_preview import build_preview

ROOT = Path(__file__).resolve().parent


class PreviewTests(unittest.TestCase):
    def test_preview_identity_content_and_stable_source_preservation(self):
        paths = [ROOT/name for name in ('release_info.py','plugin_page.html','plugin_page.js')]
        before = [path.read_bytes() for path in paths]
        original_version = release.QUEUE_VERSION
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/'preview'
            wheel = build_preview(ROOT, output, '0.7.18a1', '20261125.1')
            manifest = json.loads((output/'manifest.json').read_text(encoding='utf8'))
            for name, digest in manifest['files'].items():
                self.assertEqual(hashlib.sha256((output/name).read_bytes()).hexdigest(), digest)
            self.assertFalse(manifest['installed'])
            self.assertEqual(manifest['real_printer_acceptance'], 'pending')
            with zipfile.ZipFile(wheel) as archive:
                prefix = 'orca_plate_queue-0.7.18a1.dist-info/'
                self.assertIn('Version: 0.7.18a1', archive.read(prefix+'METADATA').decode())
                info = archive.read('orca_plate_queue/release_info.py').decode()
                self.assertIn("QUEUE_VERSION = '0.7.18a1'", info)
                self.assertIn("QUEUE_BUILD_ID = '20261125.1'", info)
                page = archive.read('orca_plate_queue/plugin_page.html').decode()
                self.assertIn('class="version">0.7.18a1</span>', page)
                self.assertIn('20261125.1', page)
                self.assertIn('not validated for automatic queue advancement', page)
                self.assertIn("PAGE_BUILD_ID='20261125.1'", archive.read('orca_plate_queue/plugin_page.js').decode())
                self.assertEqual(json.loads(archive.read('orca_plate_queue/permissions.json'))['version'], '0.7.18a1')
                rows = list(csv.reader(io.StringIO(archive.read(prefix+'RECORD').decode())))
                self.assertEqual({row[0] for row in rows},set(archive.namelist()))
                for name, digest, size in rows:
                    if name.endswith('/RECORD'):
                        continue
                    data = archive.read(name)
                    self.assertEqual(int(size), len(data))
                    self.assertEqual(digest, 'sha256='+base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode())
                    self.assertFalse(name.endswith(('.dll','.exe','.3mf','.sqlite3')))
                    if name.endswith('.py'):
                        compile(data.decode('utf8'),name,'exec')
        self.assertEqual(before,[path.read_bytes() for path in paths])
        self.assertEqual(release.QUEUE_VERSION,original_version)

    def test_stable_version_rejected_without_output(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/'out'
            with self.assertRaises(ValueError):
                build_preview(ROOT,output,'0.7.18','20261125.1')
            self.assertFalse(output.exists())

    def test_existing_output_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder)/'keep.txt'
            marker.write_bytes(b'keep')
            with self.assertRaises(ValueError):
                build_preview(ROOT,folder,'0.7.18a1','20261125.1')
            self.assertEqual(marker.read_bytes(),b'keep')


if __name__ == '__main__':
    unittest.main()
