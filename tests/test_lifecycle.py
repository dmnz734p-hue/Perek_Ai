import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from perekup.core import Store
from perekup.lifecycle import AlreadyRunning, Session
from perekup.runtime import Runtime
from run import run_desktop

ROOT = Path(__file__).resolve().parents[1]


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def child(self, code):
        return subprocess.Popen([sys.executable, '-u', '-c', code, str(self.directory)],
                                cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def test_clean_session_can_be_reopened_without_recovery(self):
        with Session(self.directory) as session:
            self.assertFalse(session.recovered)
            with self.assertRaises(AlreadyRunning):
                with Session(self.directory): pass
            session.mark_clean()
        with Session(self.directory) as session:
            self.assertFalse(session.recovered)
            session.mark_clean()
        self.assertEqual(json.loads((self.directory/'session.json').read_text())['status'], 'clean')
        self.assertTrue((self.directory/'instance.lock').exists())

    def test_context_return_alone_does_not_claim_clean_shutdown(self):
        with Session(self.directory): pass
        with Session(self.directory) as session:
            self.assertTrue(session.recovered)

    def test_corrupt_marker_requires_recovery(self):
        for raw in ('{bad', '[]', '{"version":2,"status":"clean"}', 'x'*65537):
            with self.subTest(raw=raw[:40]):
                (self.directory/'session.json').write_text(raw)
                with Session(self.directory) as session:
                    self.assertTrue(session.recovered)

    def test_marker_write_failure_releases_os_lock(self):
        with patch.object(Session, '_write_marker', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                with Session(self.directory): pass
        with Session(self.directory) as session:
            session.mark_clean()

    def test_atomic_clean_write_failure_preserves_dirty_marker(self):
        with Session(self.directory) as session:
            with patch('perekup.lifecycle.os.replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError): session.mark_clean()
            self.assertFalse(session.clean)
        self.assertEqual(list(self.directory.glob('.session-*')), [])
        with Session(self.directory) as session:
            self.assertTrue(session.recovered)

    def test_subprocess_concurrency_excludes_second_owner(self):
        owner = self.child('''
import sys
from perekup.lifecycle import Session
with Session(sys.argv[1]) as session:
 print('READY',flush=True)
 if sys.stdin.readline().strip()=='clean': session.mark_clean()
''')
        try:
            self.assertEqual(owner.stdout.readline().strip(), 'READY')
            challenger = self.child('''
import sys
from perekup.lifecycle import AlreadyRunning,Session
try:
 with Session(sys.argv[1]): print('UNSAFE')
except AlreadyRunning: print('BLOCKED')
''')
            stdout, stderr = challenger.communicate(timeout=10)
            self.assertEqual(challenger.returncode, 0, stderr)
            self.assertEqual(stdout.strip(), 'BLOCKED')
        finally:
            stdout, stderr = owner.communicate('clean\n', timeout=10)
        self.assertEqual(owner.returncode, 0, stderr)
        with Session(self.directory) as session:
            self.assertFalse(session.recovered)
            session.mark_clean()

    def test_real_subprocess_crash_releases_lock_and_pauses_runtime(self):
        crashed = self.child('''
import os,sys
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.lifecycle import Session
with Session(sys.argv[1]):
 r=Runtime(Store(Path(sys.argv[1])/'data.sqlite'))
 r.command('запуск'); r.command('бюджет 500000')
 os._exit(17)
''')
        stdout, stderr = crashed.communicate(timeout=10)
        self.assertEqual(crashed.returncode, 17, stderr)
        def desktop_main(*, data_dir, recovered):
            self.assertTrue(recovered)
            settings = Runtime(Store(data_dir/'data.sqlite')).settings()
            self.assertTrue(settings['paused'])
            self.assertIsNone(settings['pending_budget'])
            return True
        self.assertTrue(run_desktop(desktop_main, self.directory))
        with Session(self.directory) as session:
            self.assertFalse(session.recovered)
            session.mark_clean()

    def test_app_exception_and_undrained_workers_leave_dirty(self):
        def failure(**kwargs): raise RuntimeError('app failure')
        with self.assertRaises(RuntimeError): run_desktop(failure, self.directory)
        self.assertFalse(run_desktop(lambda **kwargs: False, self.directory))
        with Session(self.directory) as session:
            self.assertTrue(session.recovered)

    def test_corrupt_database_stays_dirty_and_never_opens_desktop(self):
        with Session(self.directory): pass
        (self.directory/'data.sqlite').write_bytes(b'broken database')
        with self.assertRaises(ValueError):
            run_desktop(lambda **kwargs: self.fail('UI must not open'), self.directory)
        self.assertEqual(json.loads((self.directory/'session.json').read_text())['status'], 'running')

    def test_mark_clean_requires_active_lock(self):
        session = Session(self.directory)
        with self.assertRaises(RuntimeError): session.mark_clean()

    def test_clean_marker_does_not_hide_later_database_corruption(self):
        self.assertTrue(run_desktop(lambda **kwargs: True,self.directory))
        (self.directory/'data.sqlite').write_bytes(b'later corruption')
        with self.assertRaises(ValueError):
            run_desktop(lambda **kwargs:self.fail('Corrupt DB must not open UI'),self.directory)

    @unittest.skipUnless(os.name == 'nt', 'Requires actual Windows named mutex')
    def test_native_windows_mutex_excludes_other_data_dir_and_releases(self):
        # Separate files cannot share a file lock; only the Windows kernel mutex
        # can exclude this challenger. These are our own disposable processes.
        owner = self.child('''
import sys
from perekup.lifecycle import Session
with Session(sys.argv[1]) as session:
 print('READY',flush=True)
 if sys.stdin.readline().strip()=='clean': session.mark_clean()
''')
        try:
            self.assertEqual(owner.stdout.readline().strip(), 'READY')
            challenger = self.child('''
import sys
from pathlib import Path
from perekup.lifecycle import AlreadyRunning,Session
try:
 with Session(Path(sys.argv[1])/'other-data-dir'): print('UNSAFE')
except AlreadyRunning: print('MUTEX_BLOCKED')
''')
            stdout, stderr = challenger.communicate(timeout=10)
            self.assertEqual(challenger.returncode, 0, stderr)
            self.assertEqual(stdout.strip(), 'MUTEX_BLOCKED')
            self.assertFalse((self.directory/'other-data-dir'/'session.json').exists())
        finally:
            stdout, stderr = owner.communicate('clean\n', timeout=10)
        self.assertEqual(owner.returncode, 0, stderr)
        # Normal exit must close the named kernel handle, not merely the file lock.
        with Session(self.directory/'other-data-dir') as session:
            self.assertFalse(session.recovered)
            session.mark_clean()
