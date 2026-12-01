"""Build an offline, clearly labelled Stage 3 preview without changing stable sources."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]


def build_preview(root, output, version, build_id, sparse_materials=False):
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:a|b|rc)\d+', version):
        raise ValueError('An explicit prerelease version is required')
    if not re.fullmatch(r'\d{8}\.\d+', build_id):
        raise ValueError('Expected YYYYMMDD.N build ID')
    output = Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError('Use an empty output directory; existing artifacts are never overwritten')
    sys.path.insert(0, str(root))
    import build_public_release as release
    stable_version, stable_build = release.QUEUE_VERSION, release.QUEUE_BUILD_ID
    entries = release.runtime_entries()
    key = 'orca_plate_queue/queue_domain.py'
    source = entries[key].decode('utf8')
    source, count = re.subn(r'^STANDARD_SPARSE_PREVIEW = (?:True|False)$',
        'STANDARD_SPARSE_PREVIEW = '+str(bool(sparse_materials)), source, flags=re.M)
    if count != 1:raise ValueError('Sparse preview marker missing')
    entries[key] = source.encode('utf8')
    for name in ('release_info.py', 'plugin_page.html', 'plugin_page.js'):
        key = 'orca_plate_queue/' + name
        text = entries[key].decode('utf8')
        if stable_build not in text:
            raise ValueError('Build marker missing: ' + name)
        text = text.replace(stable_build, build_id).replace(stable_version, version)
        entries[key] = text.encode('utf8')
    key = 'orca_plate_queue/plugin_page.html'
    page = entries[key].decode('utf8')
    notice = ('<aside role="note" style="margin:16px;padding:14px;border:1px solid #d6a349;'
              'border-radius:10px;background:#fff7e8;color:#603d0a">'
              '<strong>Stage 3 联调预览 / Integration preview</strong><br>'
              '队列自主跟踪验证包：完整原生证据优先；缺少时核对本次运行历史和持续空闲。本版需现场验证。'
              '<br>Queue-owned lifecycle checks or complete native evidence are required. '
              'This preview is not validated for automatic queue advancement.</aside>')
    if '<body>' not in page:
        raise ValueError('Page body marker missing')
    entries[key] = page.replace('<body>', '<body>\n' + notice, 1).encode('utf8')
    if sparse_materials:
        key = 'orca_plate_queue/plugin_page.html'
        page = entries[key].decode('utf8')
        notice = ('<aside role="note" style="margin:16px;padding:14px;border:1px solid #d6a349;border-radius:10px;background:#fff7e8;color:#603d0a">'
                  '<strong>耗材映射兼容验证 / Material mapping preview</strong><br>'
                  '需要 Open Bamboo 0.2.66 或更新版。本盘耗材保留原编号，未使用的尾项由接口省略；请先现场单盘验证 AMS 进料。'
                  '<br>Original source IDs are preserved. Trailing unused entries are omitted by the API; verify feeding with a supervised single plate.</aside>')
        entries[key] = page.replace('<body>','<body>\n'+notice,1).encode('utf8')
    for name, data in entries.items():
        if name.endswith('.py'):
            compile(data.decode('utf8'), name, 'exec')
    notice_bytes = (root / 'NOTICE').read_bytes() + (
        '\nStage 3 integration preview ' + version + ' / ' + build_id + '\n'
        'Not a stable release. No native binaries, installation or printer commands.\n').encode()
    try:
        release.QUEUE_VERSION = version
        wheel = release.wheel_bytes(entries, (root / 'LICENSE').read_bytes(), notice_bytes)
    finally:
        release.QUEUE_VERSION = stable_version
    readme = (f"# Orca Plate Queue {version} / {build_id}\n\n"
              "本包为现场验证版；安装同目录 WHL 后完整重启 Orca，并核对页头版本。\n"
              "保留上一版安装包和队列数据备份。包内没有联网 DLL，不会自行安装或发送任务。\n\n"
              "Install the adjacent wheel locally, restart Orca, and verify the header version. "
              "Keep the previous package and a queue-data backup. No networking DLL is included.\n\n"
              + (root / 'docs/queue-owned-lifecycle.md').read_text(encoding='utf8').replace('0.7.18a12 / 20261201.2', f'{version} / {build_id}'))
    if sparse_materials:
        readme += ("\n稀疏耗材验证已启用：保留源耗材编号，接口可能省略未使用尾项。"
                   "稳定构建仍关闭此开关；先现场核对实际 AMS 进料槽位。\n"
                   "Sparse-material preview is enabled; verify actual AMS feeding before queue testing.\n")
    artifacts = {'Orca_Plate_Queue_win_x86_64.whl': wheel,
                 'README.md': readme.encode('utf8')}
    manifest = dict(version=version, build_id=build_id, channel='stage3-integration-preview',
                    stable_source_version=stable_version, target_plugin='0.2.66',
                    target_native='v2.5.14',
                    target_revision='508e51002cc0fe9129a2a7022f24aac01e9156de',
                    optional_native_correlation_plugin='0.2.67',
                    completion_policy='native_preferred_then_queue_finish_idle_v1',
                    correlation_pr='https://github.com/persano/open-bamboo-networking/pull/11',
                    author_reported_correlation_revision='c6291e376cca2848fbe92bcc1ab19881c776a9db',
                    upstream_publication_status_at_20261130='author_announced_hub_publication_in_progress; latest_public_release_0.2.66',
                    automatic_queue_acceptance='queue_owned_policy_enabled; supervised_A1_acceptance_pending',
                    installed=False, real_printer_acceptance='pending', sparse_material_preview=bool(sparse_materials),
                    bundled_native_libraries=False,
                    files={name: hashlib.sha256(data).hexdigest() for name, data in artifacts.items()})
    output.mkdir(parents=True, exist_ok=True)
    for name, data in artifacts.items():
        (output / name).write_bytes(data)
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf8')
    return output / 'Orca_Plate_Queue_win_x86_64.whl'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    parser.add_argument('--build-id', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--sparse-materials', action='store_true', help='Enable supervised sparse/trailing-unused material mapping preview')
    args = parser.parse_args()
    print(build_preview(ROOT, args.output, args.version, args.build_id, sparse_materials=args.sparse_materials))
