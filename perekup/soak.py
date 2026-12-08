"""Measured heartbeat evidence, never a substitute for product acceptance.

Each Monitor is one process-local measurement session. Durations from different
UUIDs are deliberately never added together; UTC is only an observation label.
"""
import json
import math
import sqlite3
import threading
import time
import uuid
from .core import now

REQUIRED_SECONDS = 168 * 60 * 60
SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS soak_runs(
        run_id TEXT PRIMARY KEY, opened_utc TEXT NOT NULL, closed_utc TEXT,
        clean INTEGER, synthetic INTEGER NOT NULL, max_gap REAL NOT NULL,
        integrity_interval REAL NOT NULL, measured_seconds REAL NOT NULL DEFAULT 0,
        sample_count INTEGER NOT NULL DEFAULT 0, integrity_checks INTEGER NOT NULL DEFAULT 0,
        error_count INTEGER NOT NULL DEFAULT 0, gap_count INTEGER NOT NULL DEFAULT 0,
        largest_gap REAL NOT NULL DEFAULT 0)''',
    '''CREATE TABLE IF NOT EXISTS soak_samples(
        run_id TEXT NOT NULL REFERENCES soak_runs(run_id), sequence INTEGER NOT NULL,
        utc TEXT NOT NULL, elapsed_seconds REAL NOT NULL, gap_seconds REAL NOT NULL,
        counts_json TEXT NOT NULL, runtime_status TEXT NOT NULL,
        integrity_status TEXT NOT NULL, errors_json TEXT NOT NULL,
        PRIMARY KEY(run_id,sequence))''',
)


class Monitor:
    def __init__(self, store, *, monotonic=None, utc_now=None, max_gap=45.0,
                 integrity_interval=300.0):
        if (not math.isfinite(max_gap) or max_gap < 1 or
                not math.isfinite(integrity_interval) or integrity_interval < 1):
            raise ValueError('Интервалы измерения должны быть конечными и положительными')
        self.store = store
        self.run_id = uuid.uuid4().hex
        self.synthetic = monotonic is not None or utc_now is not None
        self._clock = monotonic if monotonic is not None else time.monotonic
        self._utc = utc_now if utc_now is not None else now
        self._start = float(self._clock())
        if not math.isfinite(self._start):
            raise ValueError('Некорректные монотонные часы')
        self._last = self._start
        self._largest_gap = 0.0
        self._last_integrity = None
        self._pending_errors = []
        self._closed = False
        self._mutex = threading.RLock()
        self.max_gap = float(max_gap)
        self.integrity_interval = float(integrity_interval)
        with store.db() as c:
            for statement in SCHEMA: c.execute(statement)
            c.execute('INSERT INTO soak_runs(run_id,opened_utc,synthetic,max_gap,integrity_interval) VALUES(?,?,?,?,?)',
                      (self.run_id, self._utc(), int(self.synthetic), self.max_gap, self.integrity_interval))

    def sample(self):
        with self._mutex:
            return self._sample()

    def _sample(self, force_integrity=False):
        if self._closed:
            raise RuntimeError('Сессия измерения закрыта')
        errors = list(self._pending_errors)
        try:
            current = float(self._clock())
        except (TypeError, ValueError, OverflowError, OSError):
            current = float('nan')
        if not math.isfinite(current) or current < self._last:
            errors.append('monotonic_clock_invalid')
            current = self._last
        gap = current - self._last
        self._largest_gap = max(self._largest_gap, gap)
        elapsed = current - self._start
        if gap > self.max_gap:
            errors.append('heartbeat_gap')
        self._last = current
        counts = {}
        status = 'unknown'
        integrity = 'not_checked'
        checked = False
        try:
            with self.store.db() as c:
                for name, sql in (
                    ('listings', 'SELECT COUNT(*) FROM listings'),
                    ('tasks_pending', "SELECT COUNT(*) FROM tasks WHERE status='pending'"),
                    ('drafts', "SELECT COUNT(*) FROM messages WHERE status='draft'"),
                ):
                    counts[name] = c.execute(sql).fetchone()[0]
                settings = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_settings'").fetchone()
                if settings:
                    row = c.execute('SELECT paused FROM runtime_settings WHERE id=1').fetchone()
                    status = 'paused' if row and row[0] else 'allowed'
                else:
                    status = 'not_initialized'
                if force_integrity or self._last_integrity is None or elapsed-self._last_integrity >= self.integrity_interval:
                    checked = True
                    rows = c.execute('PRAGMA quick_check').fetchall()
                    ok = len(rows) == 1 and rows[0][0] == 'ok'
                    foreign_keys_ok = c.execute('PRAGMA foreign_key_check').fetchone() is None
                    integrity = 'ok' if ok and foreign_keys_ok else 'error'
                    if integrity == 'error': errors.append('sqlite_integrity_failed')
                row = c.execute('SELECT sample_count FROM soak_runs WHERE run_id=?', (self.run_id,)).fetchone()
                sequence = row[0] + 1
                c.execute('INSERT INTO soak_samples VALUES(?,?,?,?,?,?,?,?,?)',
                          (self.run_id, sequence, self._utc(), elapsed, gap,
                           json.dumps(counts, sort_keys=True), status, integrity, json.dumps(errors)))
                c.execute('''UPDATE soak_runs SET measured_seconds=?,sample_count=?,
                          integrity_checks=integrity_checks+?,error_count=error_count+?,
                          gap_count=gap_count+?,largest_gap=MAX(largest_gap,?) WHERE run_id=?''',
                          (elapsed, sequence, int(checked), len(errors), errors.count('heartbeat_gap'), self._largest_gap, self.run_id))
            if checked: self._last_integrity = elapsed
            self._pending_errors.clear()
            return {'run_id': self.run_id, 'persisted': True, 'sequence': sequence,
                    'elapsed_seconds': elapsed, 'gap_seconds': gap, 'counts': counts,
                    'runtime_status': status, 'integrity_status': integrity,
                    'errors': errors, 'synthetic': self.synthetic}
        except (sqlite3.Error, OSError):
            # Never log SQL text, message bodies, credentials, or raw exception data.
            self._pending_errors = errors + ['sqlite_sample_failed']
            return {'run_id': self.run_id, 'persisted': False, 'elapsed_seconds': elapsed,
                    'errors': list(self._pending_errors), 'synthetic': self.synthetic}

    def close(self, clean):
        if type(clean) is not bool:
            raise ValueError('Укажите фактический результат завершения')
        with self._mutex:
            if self._closed: return self.report()
            final = self._sample(force_integrity=True)
            with self.store.db() as c:
                c.execute('UPDATE soak_runs SET clean=?,closed_utc=?,error_count=error_count+? WHERE run_id=?',
                          (int(clean and final['persisted']), self._utc(),
                           len(self._pending_errors), self.run_id))
            self._pending_errors.clear()
            self._closed = True
            return self.report()

    @staticmethod
    def _report(c, run_id):
        row = c.execute('SELECT * FROM soak_runs WHERE run_id=?', (run_id,)).fetchone()
        if row is None: return None
        report = dict(row)
        report['synthetic'] = bool(report['synthetic'])
        report['clean_shutdown'] = None if report['clean'] is None else bool(report.pop('clean'))
        report.pop('clean', None)
        report['status'] = 'open' if report['closed_utc'] is None else 'closed'
        healthy = report['error_count'] == 0 and report['gap_count'] == 0 and report['integrity_checks'] > 0
        report['sampling_healthy'] = healthy
        report['required_seconds'] = REQUIRED_SECONDS
        report['sampling_profile_supported'] = report['max_gap'] <= 45 and report['integrity_interval'] <= 300
        report['duration_requirement_met'] = (not report['synthetic'] and healthy and
            report['sampling_profile_supported'] and
            report['clean_shutdown'] is True and report['sample_count'] >= 2 and
            report['measured_seconds'] >= REQUIRED_SECONDS)
        report['product_acceptance'] = False
        return report

    def report(self):
        with self._mutex:
            with self.store.db() as c:
                result = self._report(c, self.run_id)
            if self._pending_errors:
                result['unpersisted_errors'] = list(self._pending_errors)
                result['sampling_healthy'] = False
                result['duration_requirement_met'] = False
            return result

    @classmethod
    def reports(cls, store, limit=20):
        """Read past sessions without starting a new one; no aggregate duration."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('Допустимо от 1 до 1000 отчётов')
        with store.db() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='soak_runs'").fetchone():
                return []
            ids = [row[0] for row in c.execute('SELECT run_id FROM soak_runs ORDER BY rowid DESC LIMIT ?', (limit,))]
            return [cls._report(c, run_id) for run_id in ids]
