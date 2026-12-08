"""Synthetic clock tests are explicit; only the brief timing test uses real time."""
from contextlib import contextmanager, closing
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from perekup.core import Store
from perekup.runtime import Runtime
from perekup.soak import Monitor, REQUIRED_SECONDS


class SyntheticClock:
    def __init__(self): self.value = 100.0
    def __call__(self): return self.value
    def advance(self, seconds): self.value += seconds


class SoakTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name)/'data.sqlite')
        self.runtime = Runtime(self.store)
        self.clock = SyntheticClock()

    def tearDown(self): self.tmp.cleanup()

    def monitor(self, **kwargs):
        return Monitor(self.store, monotonic=self.clock, **kwargs)

    def test_synthetic_normal_samples_record_counts_and_intervals(self):
        self.store.ingest('manual', '1', 'SECRET BODY MUST NOT APPEAR IN EVIDENCE', 500000)
        monitor = self.monitor(max_gap=45, integrity_interval=300)
        first = monitor.sample()
        self.assertEqual(first['counts'], {'listings': 1, 'tasks_pending': 1, 'drafts': 0})
        self.assertEqual(first['integrity_status'], 'ok')
        self.clock.advance(30)
        self.assertEqual(monitor.sample()['integrity_status'], 'not_checked')
        report = monitor.close(clean=True)
        self.assertEqual(report['measured_seconds'], 30)
        self.assertEqual(report['integrity_checks'], 2)
        self.assertTrue(report['synthetic'])
        self.assertTrue(report['sampling_healthy'])
        self.assertEqual(report['max_gap'], 45)
        self.assertEqual(report['integrity_interval'], 300)
        self.assertNotIn('SECRET', str(report))
        self.assertFalse(report['duration_requirement_met'])
        self.assertFalse(report['product_acceptance'])

    def test_synthetic_utc_jump_cannot_inflate_monotonic_duration(self):
        utc = ['2026-01-01T00:00:00+00:00']
        monitor = self.monitor(utc_now=lambda: utc[0])
        monitor.sample()
        utc[0] = '2030-01-01T00:00:00+00:00'
        self.clock.advance(5)
        report = monitor.close(clean=True)
        self.assertEqual(report['measured_seconds'], 5)
        self.assertFalse(report['duration_requirement_met'])

    def test_synthetic_elapsed_168_hours_never_claims_actual_test(self):
        monitor = self.monitor(max_gap=REQUIRED_SECONDS+1)
        monitor.sample()
        self.clock.advance(REQUIRED_SECONDS)
        report = monitor.close(clean=True)
        self.assertGreaterEqual(report['measured_seconds'], REQUIRED_SECONDS)
        self.assertFalse(report['duration_requirement_met'])
        self.assertFalse(report['product_acceptance'])

    def test_synthetic_gap_invalidates_session(self):
        monitor = self.monitor()
        monitor.sample(); self.clock.advance(46)
        result = monitor.sample()
        self.assertIn('heartbeat_gap', result['errors'])
        report = monitor.close(clean=True)
        self.assertEqual(report['gap_count'], 1)
        self.assertEqual(report['largest_gap'], 46)
        self.assertFalse(report['sampling_healthy'])

    def test_synthetic_regressing_and_nonfinite_monotonic_clock_invalidates(self):
        monitor = self.monitor()
        monitor.sample(); self.clock.advance(-1)
        self.assertIn('monotonic_clock_invalid', monitor.sample()['errors'])
        self.clock.value = float('nan')
        self.assertIn('monotonic_clock_invalid', monitor.sample()['errors'])
        report = monitor.close(clean=False)
        self.assertFalse(report['sampling_healthy'])
        self.assertEqual(report['measured_seconds'], 0)

    def test_synthetic_periodic_integrity_detects_actual_fk_violation(self):
        monitor = self.monitor(integrity_interval=60)
        monitor.sample()
        with closing(sqlite3.connect(self.store.path)) as c, c:
            c.execute("INSERT INTO tasks(listing_id,kind,priority,event_key,at) VALUES(999,'reply',0,'bad','now')")
        self.clock.advance(30)
        self.assertEqual(monitor.sample()['integrity_status'], 'not_checked')
        self.clock.advance(30)
        sample = monitor.sample()
        self.assertEqual(sample['integrity_status'], 'error')
        self.assertIn('sqlite_integrity_failed', sample['errors'])
        self.assertFalse(monitor.close(clean=True)['sampling_healthy'])

    def test_sqlite_sample_failure_is_reported_without_raw_error_and_persists_on_recovery(self):
        monitor = self.monitor()
        monitor.sample()
        @contextmanager
        def broken():
            raise sqlite3.OperationalError('SECRET SQLITE CONTENT')
            yield
        with patch.object(self.store, 'db', broken):
            result = monitor.sample()
        self.assertFalse(result['persisted'])
        self.assertNotIn('SECRET', str(result))
        self.assertFalse(monitor.report()['sampling_healthy'])
        next_sample = monitor.sample()
        self.assertIn('sqlite_sample_failed', next_sample['errors'])
        report = monitor.close(clean=True)
        self.assertGreater(report['error_count'], 0)
        self.assertFalse(report['sampling_healthy'])

    def test_prior_open_and_closed_runs_are_not_combined_or_rewritten(self):
        first = self.monitor()
        first.sample(); self.clock.advance(30); first.sample()
        second = self.monitor()
        second.sample(); self.clock.advance(30); second.close(clean=True)
        reports = Monitor.reports(self.store)
        self.assertEqual(len(reports), 2)
        self.assertNotEqual(reports[0]['run_id'], reports[1]['run_id'])
        self.assertEqual({row['measured_seconds'] for row in reports}, {30})
        self.assertEqual(reports[1]['status'], 'open')
        self.assertIsNone(reports[1]['clean_shutdown'])
        self.assertNotIn('total_seconds', str(reports))
        self.assertTrue(all(not row['duration_requirement_met'] for row in reports))

    def test_reports_before_first_monitor_does_not_create_session(self):
        self.assertEqual(Monitor.reports(self.store), [])
        with self.store.db() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='soak_runs'").fetchone())

    def test_closed_monitor_rejects_more_samples_and_close_is_idempotent(self):
        monitor = self.monitor()
        expected = monitor.close(clean=False)
        self.assertEqual(monitor.close(clean=True), expected)
        with self.assertRaises(RuntimeError): monitor.sample()

    def test_actual_brief_monotonic_measurement_is_only_short_evidence(self):
        # Actual process time; no injected clocks and no simulated long run.
        monitor = Monitor(self.store)
        monitor.sample()
        time.sleep(0.02)
        report = monitor.close(clean=True)
        self.assertFalse(report['synthetic'])
        self.assertGreater(report['measured_seconds'], 0.01)
        self.assertLess(report['measured_seconds'], 30)
        self.assertTrue(report['sampling_healthy'])
        self.assertFalse(report['duration_requirement_met'])
        self.assertFalse(report['product_acceptance'])
