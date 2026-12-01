"""Assess isolated probe evidence; successful execution is not compatibility acceptance.

Exit 0: compared source-level values match and the tested open expression works.
Exit 1: differences remain. Exit 2: incomplete/invalid evidence.
None of these outcomes certifies installed libraries, printer completion or live printing.
"""
import argparse
import json
from pathlib import Path
import re

MAPPING_CASES = {'ams_4', 'ams_two_materials', 'second_ams', 'external',
                 'sparse_source_9', 'sparse_with_trailing_unused'}
PATH_CASES = {'ascii', 'chinese', 'chinese_extended', 'latin', 'emoji',
              'emoji_extended', 'long_ascii', 'long_ascii_extended'}
CLOUD_FIELDS = ('useAms', 'amsMapping', 'amsMapping2', 'amsDetailMapping')


def indexed(rows, cases, label):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(label + ': expected case rows')
    names = [row.get('case') for row in rows]
    if any(not isinstance(name, str) for name in names) or len(names) != len(set(names)) or set(names) != cases:
        raise ValueError(label + ': missing, duplicate or unknown case')
    return {row['case']: row for row in rows}


def assess(mapping, paths, manifest):
    if not isinstance(manifest, dict) or not re.fullmatch(r'[0-9a-f]{40}', str(manifest.get('upstream_revision', ''))):
        raise ValueError('A pinned upstream revision is required')
    files = manifest.get('files')
    required = {'src/queue_api.cpp','src/cloud_print.cpp','src/zip_read.cpp','legacy/queue_commands.inc'}
    if not isinstance(files, dict) or not required.issubset(files) or any(not re.fullmatch(r'[0-9a-f]{64}', str(value)) for value in files.values()):
        raise ValueError('Missing or invalid source hashes')
    mapping = indexed(mapping, MAPPING_CASES, 'mapping')
    paths = indexed(paths, PATH_CASES, 'paths')
    differences = []
    for case, row in sorted(mapping.items()):
        for side in ('legacy', 'standard'):
            value = row.get(side)
            cloud = value.get('cloud') if isinstance(value, dict) else None
            if not isinstance(cloud, dict) or not set(CLOUD_FIELDS).issubset(cloud):
                raise ValueError(case + ': missing cloud fields on ' + side)
            if type(cloud['useAms']) is not bool or any(not isinstance(cloud[key], list) for key in CLOUD_FIELDS[1:]):
                raise ValueError(case + ': invalid cloud field types')
        for field in CLOUD_FIELDS:
            old, new = row['legacy']['cloud'][field], row['standard']['cloud'][field]
            if old != new:
                differences.append(dict(case=case, field=field, legacy=old, standard=new))
    mode = manifest.get('path_open_mode', 'utf8_narrow')
    if mode not in ('utf8_narrow', 'os.open_path'):
        raise ValueError('Unknown upstream path opener')
    if mode == 'os.open_path' and 'include/obn/os_compat.hpp' not in files:
        raise ValueError('Missing upstream Unicode-path header evidence')
    failures = []
    narrow_failures = []
    slurp_failures = []
    for case, row in sorted(paths.items()):
        if row.get('utf8_wide_extended_control') is not True:
            raise ValueError(case + ': fixture existence/control failed')
        if type(row.get('utf8_narrow')) is not bool:
            raise ValueError(case + ': missing tested open result')
        if not row['utf8_narrow']:
            narrow_failures.append(case)
        if mode == 'os.open_path' or 'upstream_open' in row:
            if type(row.get('upstream_open')) is not bool or type(row.get('upstream_slurp')) is not bool:
                raise ValueError(case + ': missing actual upstream opener/slurp result')
            if not row['upstream_open']:
                failures.append(case)
            if not row['upstream_slurp']:
                slurp_failures.append(case)
        elif not row['utf8_narrow']:
            failures.append(case)
    return dict(revision=manifest['upstream_revision'],
                status='differences_remain' if differences or failures or slurp_failures else 'isolated_checks_match',
                material_differences=differences, tested_narrow_open_failures=narrow_failures,
                tested_upstream_open_failures=failures, actual_slurp_failures=slurp_failures, path_open_mode=mode,
                trailing_unused_length='unresolved_contract_question' if any(
                    d['case']=='sparse_with_trailing_unused' and d['field']=='amsMapping' for d in differences) else 'no_difference_observed',
                installed_library_acceptance='not_assessed',
                job_completion_correlation='not_assessed', live_printer_acceptance='not_assessed',
                scope='Isolated source builders, checked opening expressions and extracted slurp_file only; full hash/ZIP/FTPS paths are not assessed. Wide-path controls are not evidence of an upstream fix. '
                      'After upstream reader changes, update the extracting probe before assessing new evidence.')


def read_report(folder):
    def read(name):
        return json.loads((Path(folder)/name).read_text(encoding='utf8'))
    return assess(read('mapping-results.json'), read('paths-results.json'), read('source-manifest.json'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    try:
        report = read_report(args.evidence)
    except (ValueError, OSError, TypeError) as error:
        print(json.dumps(dict(status='invalid_evidence', error=str(error)), ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report['status']=='differences_remain' else 0


if __name__=='__main__':
    raise SystemExit(main())
