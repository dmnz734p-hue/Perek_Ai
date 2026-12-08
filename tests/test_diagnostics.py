import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import sqlite3
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class DiagnosticsTests(unittest.TestCase):
    def test_self_check_closes_handles_before_removing_temporary_files(self):
        from perekup.diagnostics import self_check
        original=sqlite3.connect
        opened=[]
        def track(*args,**kwargs):
            connection=original(*args,**kwargs);opened.append(connection);return connection
        with patch('sqlite3.connect',side_effect=track):
            self.assertTrue(self_check()['passed'])
        self.assertGreater(len(opened),0)
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError): connection.execute('SELECT 1')

    def test_self_check_does_not_touch_owner_data(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            working = base / 'PerekupAI' / 'data.sqlite'
            working.parent.mkdir()
            working.write_bytes(b'owner database must not be opened even if malformed')
            report = base / 'smoke.json'
            result = subprocess.run([sys.executable, str(ROOT / 'run.py'), '--self-check', str(report)],
                                    env={**os.environ, 'LOCALAPPDATA': str(base)},
                                    cwd=directory, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            evidence = json.loads(report.read_text(encoding='utf-8'))
            self.assertTrue(evidence['passed'])
            self.assertFalse(evidence['frozen'])
            self.assertIn('live integrations', evidence['not_tested'])
            self.assertEqual(working.read_bytes(), b'owner database must not be opened even if malformed')

    def test_self_check_refuses_to_replace_existing_report(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / 'existing.sqlite'
            report.write_bytes(b'preserve this file')
            result = subprocess.run([sys.executable, str(ROOT / 'run.py'), '--self-check', str(report)],
                                    cwd=directory, capture_output=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(report.read_bytes(), b'preserve this file')
