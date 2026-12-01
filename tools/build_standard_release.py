"""Build the standard API release offline, with no installer or printer access."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build_public_release as release
from ci.publish_orcacloud import validate_wheel


def build_release(root=ROOT, output=None):
    root = Path(root)
    version, build_id = release.QUEUE_VERSION, release.QUEUE_BUILD_ID
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError('A stable X.Y.Z source version is required')
    output = Path(output or root/('public-release-'+version)).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError('Use an empty output directory; releases are never overwritten')
    entries = release.runtime_entries()
    for name, data in entries.items():
        if name.endswith('.py'): compile(data.decode('utf8'), name, 'exec')
    for name in ('release_info.py', 'plugin_page.html', 'plugin_page.js'):
        if build_id not in entries['orca_plate_queue/'+name].decode('utf8'):
            raise ValueError('Build identity mismatch: '+name)
    if 'STANDARD_SPARSE_PREVIEW = True' not in entries['orca_plate_queue/queue_domain.py'].decode():
        raise ValueError('Validated sparse-material mapping must remain enabled')
    if 'Integration preview' in entries['orca_plate_queue/plugin_page.html'].decode():
        raise ValueError('Preview banner in stable page')
    wheel = release.wheel_bytes(entries, (root/'LICENSE').read_bytes(), (root/'NOTICE').read_bytes())
    validate_wheel(wheel, version)
    # Explicit source allowlist; never enumerate user data, build directories or credentials.
    names = set(release.SOURCES) | {
        'LICENSE','NOTICE','README.md','tools/build_standard_release.py',
        'test_standard_release.py','docs/releases/v'+version+'.md'}
    source = {}
    for name in sorted(names):
        data = (root/name).read_bytes()
        if name == 'swap_support.py': data = release.public_source(data.decode('utf8')).encode('utf8')
        source['orca-queue/'+name] = data
    artifacts = {
        release.WHEEL_NAME: wheel,
        'source-'+version+'.zip': release.archive_bytes(source),
        'README.md': (root/'README.md').read_bytes(),
        'RELEASE_NOTES.md': (root/('docs/releases/v'+version+'.md')).read_bytes(),
        'LICENSE': (root/'LICENSE').read_bytes(), 'NOTICE': (root/'NOTICE').read_bytes()}
    # Keep screenshot links usable in the unpacked release README.
    for image in (root/'docs/images').glob('*.png'):
        if image.name in ('icon.png','overview.png','materials.png','swap.png'):
            artifacts['docs/images/'+image.name] = image.read_bytes()
    artifacts['docs/releases/v'+version+'.md'] = artifacts['RELEASE_NOTES.md']
    manifest = dict(version=version, build_id=build_id, release_channel='stable',
        platform='windows-x64', minimum_standard_api_plugin='0.2.66',
        capability_gated=True, bundled_native_libraries=False, connection_installer=False,
        completion_policy='native_preferred_then_queue_finish_idle_v1',
        promoted_from='0.7.18a12', real_printer_acceptance={
            'A1_print_swap_next_print':'user_confirmed_2026-12-01',
            'other_hardware_and_endurance':'not_claimed'},
        publicly_published=False, existing_queue_storage='v3 unchanged',
        files={n: hashlib.sha256(b).hexdigest() for n,b in artifacts.items()})
    artifacts['manifest.json'] = json.dumps(manifest,ensure_ascii=False,indent=2).encode('utf8')
    artifacts['SHA256SUMS.txt'] = ''.join(hashlib.sha256(b).hexdigest()+'  '+n+'\n'
        for n,b in sorted(artifacts.items())).encode()
    output.mkdir(parents=True,exist_ok=True)
    for name, data in artifacts.items():
        path=output/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
    return output/release.WHEEL_NAME


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    print(build_release(output=args.output))
