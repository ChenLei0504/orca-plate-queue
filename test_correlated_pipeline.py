"""Stage 3 c6291e3-shaped replies through the full Python connection chain.

Fake C allocator and temporary queue stores only; no real printer or DLL.
"""
import copy
import unittest
from queue_domain import blank_print_settings
from test_none_swap import archive
from swap_support import inspect_user_swap_file
import test_observation_pipeline as fixtures


class CorrelatedPipelineTests(unittest.TestCase):
    setUp = fixtures.ObservationPipelineTests.setUp
    tearDown = fixtures.ObservationPipelineTests.tearDown
    service = fixtures.ObservationPipelineTests.service
    set_state = fixtures.ObservationPipelineTests.set_state
    device = fixtures.ObservationPipelineTests.device

    def add_next(self):
        row = copy.deepcopy(self.s.job('pipeline'))
        row.update(id='next', status='等待')
        self.s.commit(lambda: self.s.data['jobs'].append(row))

    def configure_swap(self):
        path = archive(self.root / 'swap-none.3mf', gcode=b'G1 Y10 F1000\nM400\n')
        asset = self.s.freeze(inspect_user_swap_file(str(path)))
        settings = blank_print_settings('a1')
        settings.update(source='none', mapping={}, options=dict(
            bed_leveling=False, flow_calibration=False, timelapse=False))
        asset.update(enabled=True, no_auto_feed=True,
                     no_auto_feed_confirmed_sha256=asset['sha256'], settings=settings)
        self.s.data.update(plate_mode='automatic', auto_after_swap=True, a1_swap=asset)
        self.host.printers['a1']['command_support']['supply_modes'].append('none')

    def report(self, state='printing', **proof_changes):
        active = self.s.data['active']
        receipt = self.host.receipts[active['request_id']]
        job = self.host.jobs[receipt['job_id']]
        terminal = None
        if state in ('completed', 'failed', 'cancelled'):
            terminal = dict(state=state, error_code=0 if state=='completed' else None,
                observed_at='2026-11-30T05:00:00Z', source='printer_report',
                correlation='matched', connection_generation='connection-1', quiescent=state=='completed')
            terminal.update(proof_changes)
        # Real native job_id is the receipt identity; job_key is printer task_id.
        job.update(state=state, job_key='task-'+active['request_id'], terminal=terminal)
        self.host.printers['a1'].update(
            state='idle' if terminal else 'busy', job=dict(job, progress_percent=100 if terminal else 25))
        self.api.refresh(); self.now += 1

    def test_two_models_and_swap_end_to_end_send_each_attempt_once(self):
        self.add_next(); self.configure_swap()
        self.report(); self.s.tick()
        self.assertEqual(self.s.data['active']['identity']['job_id'], self.device()['standard_job_id'])
        self.report('completed'); self.s.tick()
        self.assertEqual(self.s.data['phase'], 'between')
        self.s.tick()
        self.assertEqual(self.s.data['active']['kind'], 'swap')
        for _ in range(3): self.s.tick()  # previous model's FINISH must not finish swap
        self.assertEqual(len(self.host.submits), 2)
        swap = self.host.submits[1]['command']['payload']
        self.assertEqual(swap['supply'], 'none'); self.assertEqual(swap['materials'], [])
        self.assertTrue(all(v is False for v in swap['options'].values()))
        self.report(); self.s.tick(); self.report('completed'); self.s.tick()
        self.assertEqual(self.s.data['phase'], 'ready')
        self.s.tick(); self.report(); self.s.tick(); self.report('completed'); self.s.tick()
        for _ in range(5): self.s.tick()
        self.assertEqual(self.s.data['phase'], 'completed')
        self.assertFalse(self.s.data['running']); self.assertIsNone(self.s.data['active'])
        self.assertEqual(len(self.host.submits), 3)
        self.assertEqual(len({p['idempotency_key'] for p in self.host.submits}), 3)
        self.assertEqual(len({p['command']['payload']['task_tag'] for p in self.host.submits}), 3)
        self.assertEqual([p['command']['payload']['supply'] for p in self.host.submits], ['ams','none','ams'])
        records=[r for r in self.s.data['journal'] if r['action']=='completion']
        self.assertEqual([r['kind'] for r in records], ['model','swap','model'])
        self.assertTrue(all(r['standard_observation']['job']['terminal']['quiescent'] for r in records))

    def test_failed_printer_snapshot_vetoes_completed_receipt_and_swap(self):
        self.add_next()
        self.configure_swap()
        self.report()
        self.s.tick()
        self.report('completed')
        self.host.printers['a1']['job']['state'] = 'failed'
        self.assertEqual(self.device()['telemetry']['gcode_state'], 'FAILED')
        self.s.tick()
        self.s.tick()
        self.assertEqual(self.s.data['phase'], 'recovery')
        self.assertIn('结果冲突', self.s.data['reason'])
        self.assertIsNotNone(self.s.data['active'])
        self.assertNotEqual(self.s.job('pipeline')['status'], '已完成')
        self.assertEqual(self.s.job('next')['status'], '等待')
        self.assertEqual(len(self.host.submits), 1)

    def test_pause_after_model_keeps_plate_and_never_sends_swap(self):
        self.add_next(); self.configure_swap(); self.s.set_pause_after('pipeline', True)
        self.report(); self.s.tick(); self.report('completed'); self.s.tick(); self.s.tick()
        self.assertFalse(self.s.data['running']); self.assertEqual(self.s.data['phase'], 'paused')
        self.assertEqual(self.s.job('next')['status'], '等待'); self.assertEqual(len(self.host.submits), 1)

    def test_manual_plate_mode_holds_after_correlated_model(self):
        self.add_next(); self.report(); self.s.tick(); self.report('completed'); self.s.tick()
        self.assertEqual(self.s.data['phase'], 'confirm_plate')
        self.assertFalse(self.s.data['running']); self.assertEqual(len(self.host.submits), 1)

    def test_other_printer_finished_does_not_complete_active_job(self):
        self.report(); self.s.tick()
        self.host.printers['p1'].update(state='idle', job=dict(
            job_id='foreign', job_key='foreign', task_tag=self.a['tag'], state='completed', progress_percent=100))
        self.api.refresh(); self.now += 1; self.s.tick()
        self.assertIsNotNone(self.s.data['active']); self.assertEqual(len(self.host.submits), 1)

    def test_every_terminal_gate_is_preserved_through_adapter_and_normalizer(self):
        self.report(); self.s.tick()
        for change in (dict(quiescent=False), dict(error_code=None), dict(error_code=False),
                       dict(correlation='unverified'), dict(source='unknown'), dict(connection_generation='old')):
            with self.subTest(change=change):
                self.report('completed', **change); self.s.tick()
                self.assertIsNotNone(self.s.data['active']); self.assertEqual(len(self.host.submits), 1)

    def mutate_after_job_get(self, mutate):
        original = self.host.result
        def result(request):
            value = original(request)
            if request['op']=='job.get': mutate()
            return value
        self.host.result = result

    def test_busy_frame_arriving_during_job_query_cannot_use_cached_idle(self):
        self.report('completed')
        def busy():
            self.host.printers['a1'].update(state='busy', job=dict(
                job_id='foreign', job_key='foreign', task_tag='another-print', state='printing', progress_percent=1))
        self.mutate_after_job_get(busy); self.s.tick()
        self.assertIsNotNone(self.s.data['active']); self.assertEqual(len(self.host.submits), 1)
        ops=[r['op'] for r in self.host.requests]
        self.assertIn('snapshot.get', ops[len(ops)-1-ops[::-1].index('job.get')+1:])

    def test_stale_frame_arriving_during_query_blocks_completion(self):
        self.report('completed')
        self.mutate_after_job_get(lambda:self.host.printers['a1'].update(status_age_ms=16000))
        self.s.tick(); self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.host.submits), 1)

    def test_library_restart_during_query_discards_old_completion(self):
        self.report('completed')
        self.mutate_after_job_get(lambda:setattr(self.host, 'instance', 'restarted'))
        self.s.tick(); self.assertIsNotNone(self.s.data['active'])
        self.assertFalse(self.s.data['running']); self.assertEqual(len(self.host.submits), 1)

    def test_snapshot_error_after_query_never_uses_cached_completion(self):
        self.report('completed')
        self.mutate_after_job_get(lambda:setattr(self.host, 'error', ('snapshot.get','device_unavailable')))
        self.s.tick(); self.assertIsNotNone(self.s.data['active'])
        self.assertEqual(len(self.host.submits), 1)

    def test_native_counter_aliases_finish_but_preserve_reported_generation(self):
        self.report();self.s.tick();self.report('completed');self.s.tick()
        self.assertIsNone(self.s.data['active'])
        entry=next(r for r in reversed(self.s.data['journal']) if r['action']=='completion')
        proof=entry['standard_observation']['job']['terminal']
        self.assertEqual(proof['connection_generation'],'g1')
        self.assertEqual(proof['reported_connection_generation'],'connection-1')
        self.assertEqual(entry['completion_decision']['source'],'native_correlated')

    def test_different_native_counter_or_unknown_spelling_stays_blocked(self):
        self.report();self.s.tick()
        for generation in ('connection-2','connection-01','other-1','CONNECTION-1','connection-1-extra','',None,True):
            with self.subTest(generation=generation):
                self.report('completed',connection_generation=generation);self.s.tick()
                self.assertIsNotNone(self.s.data['active'])
                self.assertEqual(len(self.host.submits),1)


if __name__=='__main__': unittest.main()
