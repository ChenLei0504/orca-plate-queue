"""Prevent false-green source compatibility reports; no native calls or printers."""
import copy
import json
from pathlib import Path
import unittest
from tools.assess_standard_api_probe import assess

ROOT = Path(__file__).resolve().parent


class ProbeAssessmentTests(unittest.TestCase):
    def setUp(self):
        evidence = ROOT/'verification/standard-api-20261125/released-0265'
        self.mapping = json.loads((evidence/'mapping-results.json').read_text(encoding='utf8'))
        self.paths = json.loads((evidence/'paths-results.json').read_text(encoding='utf8'))
        self.manifest = json.loads((evidence/'source-manifest.json').read_text(encoding='utf8'))

    def report(self):
        return assess(self.mapping,self.paths,self.manifest)

    def test_published_evidence_does_not_report_success(self):
        result = self.report()
        self.assertEqual(result['status'],'differences_remain')
        self.assertIn('chinese',result['tested_narrow_open_failures'])
        self.assertTrue(any(d['field']=='amsDetailMapping' for d in result['material_differences']))
        self.assertEqual(result['trailing_unused_length'],'unresolved_contract_question')

    def test_hypothetical_matching_values_do_not_certify_printer(self):
        for row in self.mapping:
            row['standard'] = copy.deepcopy(row['legacy'])
        for row in self.paths:
            row['utf8_narrow'] = True
        result = self.report()
        self.assertEqual(result['status'],'isolated_checks_match')
        self.assertEqual(result['job_completion_correlation'],'not_assessed')
        self.assertEqual(result['live_printer_acceptance'],'not_assessed')

    def test_missing_case_rejected(self):
        self.mapping.pop()
        with self.assertRaises(ValueError): self.report()

    def test_duplicate_case_rejected(self):
        self.paths.append(copy.deepcopy(self.paths[0]))
        with self.assertRaises(ValueError): self.report()

    def test_failed_fixture_control_invalidates_report(self):
        self.paths[0]['utf8_wide_extended_control'] = False
        with self.assertRaises(ValueError): self.report()

    def test_missing_fields_not_treated_as_matching_nulls(self):
        for side in ('legacy','standard'):
            del self.mapping[0][side]['cloud']['amsDetailMapping']
        with self.assertRaises(ValueError): self.report()

    def test_unpinned_or_incomplete_source_evidence_rejected(self):
        self.manifest['upstream_revision'] = 'main'
        with self.assertRaises(ValueError): self.report()

    def test_wide_controls_alone_cannot_clear_narrow_failures(self):
        self.assertTrue(all(row['utf8_wide_extended_control'] for row in self.paths))
        self.assertTrue(self.report()['tested_narrow_open_failures'])


class FixedReaderTests(unittest.TestCase):
    def test_released_0266_fixes_do_not_hide_remaining_contract_gap(self):
        from tools.assess_standard_api_probe import read_report
        report=read_report(ROOT/'verification/standard-api-20261125/released-0266')
        self.assertEqual(report['tested_upstream_open_failures'], [])
        self.assertEqual(report['actual_slurp_failures'], [])
        self.assertTrue(report['tested_narrow_open_failures'])
        self.assertEqual({d['case'] for d in report['material_differences']}, {'sparse_with_trailing_unused'})
        self.assertEqual(report['status'], 'differences_remain')
        self.assertEqual(report['job_completion_correlation'], 'not_assessed')

    def test_wide_mode_requires_actual_upstream_results(self):
        from tools.assess_standard_api_probe import assess
        folder=ROOT/'verification/standard-api-20261125/released-0266'
        mapping=json.loads((folder/'mapping-results.json').read_text())
        paths=json.loads((folder/'paths-results.json').read_text())
        manifest=json.loads((folder/'source-manifest.json').read_text())
        del paths[0]['upstream_slurp']
        with self.assertRaises(ValueError): assess(mapping,paths,manifest)

    def test_opener_guard_accepts_reviewed_multiline_and_rejects_mixed_readers(self):
        from tools.compare_standard_api import path_open_mode
        parse='bool parse_command() { out->file_path = path.as_string(); }'
        narrow='std::string sha256_file_hex() { std::ifstream in(path, std::ios::binary); }'+parse
        wide='std::string sha256_file_hex() { std::ifstream in(os::open_path(path), std::ios::binary); }'+parse
        zip_narrow='bool read_entry() { std::ifstream f(zip_path, std::ios::binary | std::ios::ate); }'
        zip_wide='bool read_entry() { std::ifstream f(obn::os::open_path(zip_path),\n    std::ios::binary | std::ios::ate); }'
        self.assertEqual(path_open_mode(narrow,zip_narrow),'utf8_narrow')
        self.assertEqual(path_open_mode(wide,zip_wide),'os.open_path')
        with self.assertRaises(ValueError): path_open_mode(wide,zip_narrow)
        with self.assertRaises(ValueError): path_open_mode(wide,zip_wide.replace('open_path','other_open'))


if __name__=='__main__':
    unittest.main()
