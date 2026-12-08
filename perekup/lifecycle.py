"""Per-data-directory OS lock and durable session state; no PID-based process killing."""
import errno
import json
import os
from pathlib import Path
import tempfile
import uuid

from .core import now


class AlreadyRunning(RuntimeError):
    pass


def default_data_dir():
    return (Path(os.getenv('LOCALAPPDATA') or Path.home()/'.local/share')/'PerekupAI').resolve()


WINDOWS_APP_MUTEX = r'Local\PerekupAIPro.App'


class _WindowsMutex:
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self._api = ctypes.WinDLL('kernel32', use_last_error=True)
        self._api.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self._api.CreateMutexW.restype = wintypes.HANDLE
        self._api.ReleaseMutex.argtypes = [wintypes.HANDLE]
        self._api.ReleaseMutex.restype = wintypes.BOOL
        self._api.CloseHandle.argtypes = [wintypes.HANDLE]
        self._api.CloseHandle.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        self._handle = self._api.CreateMutexW(None, True, WINDOWS_APP_MUTEX)
        error = ctypes.get_last_error()
        if not self._handle:
            raise ctypes.WinError(error)
        if error == 183:  # ERROR_ALREADY_EXISTS; initial ownership was not granted.
            if not self._api.CloseHandle(self._handle):
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle = None
            raise AlreadyRunning('PEREKUP AI PRO уже запущен. Закройте первое окно перед повторным запуском.')

    def close(self):
        import ctypes
        handle, self._handle = self._handle, None
        if handle is None:
            return
        error = None
        if not self._api.ReleaseMutex(handle):
            error = ctypes.get_last_error()
        if not self._api.CloseHandle(handle) and error is None:
            error = ctypes.get_last_error()
        if error is not None:
            raise ctypes.WinError(error)


class Session:
    """The caller explicitly marks clean only after all application workers drain.

    Leaving the context (even without an exception) merely releases the OS lock.
    A persistent lock file is deliberate: deleting it would permit inode races.
    """
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.marker = self.data_dir/'session.json'
        self._file = None
        self._mutex = None
        self._session_id = None
        self.recovered = False
        self.clean = False

    def __enter__(self):
        if self._file is not None:
            raise RuntimeError('Сессия уже открыта')
        self.data_dir.mkdir(parents=True, exist_ok=True)
        handle = (self.data_dir/'instance.lock').open('a+b')
        os.set_inheritable(handle.fileno(), False)
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b'\0'); handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or getattr(exc, 'winerror', None) in (33, 36):
                raise AlreadyRunning('PEREKUP AI PRO уже работает с этой базой. Закройте первое окно перед повторным запуском.') from None
            raise
        self._file = handle
        try:
            if os.name == 'nt':
                self._mutex = _WindowsMutex()
            self.recovered = self._needs_recovery()
            self._session_id = uuid.uuid4().hex
            self.clean = False
            self._write_marker('running')
            return self
        except BaseException:
            self._release()
            raise

    def _needs_recovery(self):
        try:
            with self.marker.open('rb') as source:
                raw = source.read(65537)
        except FileNotFoundError:
            return False
        if len(raw) > 65536:
            return True
        try:
            previous = json.loads(raw)
        except (ValueError, UnicodeError):
            return True
        return not (isinstance(previous, dict) and previous.get('version') == 1
                    and previous.get('status') == 'clean')

    def _write_marker(self, status):
        payload = {'version': 1, 'session_id': self._session_id, 'pid': os.getpid(),
                   'status': status, 'at': now()}
        fd, name = tempfile.mkstemp(prefix='.session-', suffix='.json', dir=self.data_dir)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as output:
                json.dump(payload, output, ensure_ascii=False)
                output.flush(); os.fsync(output.fileno())
            os.replace(name, self.marker)
            if os.name != 'nt':
                directory_fd = os.open(self.data_dir, os.O_RDONLY)
                try: os.fsync(directory_fd)
                finally: os.close(directory_fd)
        finally:
            Path(name).unlink(missing_ok=True)

    def pause_after_recovery(self, runtime):
        if self._file is None:
            raise RuntimeError('Сессия не открыта')
        if self.recovered:
            # Existing transaction/audit implementation; this clears pending budget
            # confirmation and never sends messages or resumes uncertain deliveries.
            runtime.command('стоп')
        return self.recovered

    def mark_clean(self):
        if self._file is None:
            raise RuntimeError('Сессия не открыта')
        self._write_marker('clean')
        self.clean = True

    def _release(self):
        if self._file is None:
            return
        handle, self._file = self._file, None
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
            if self._mutex is not None:
                mutex, self._mutex = self._mutex, None
                mutex.close()

    def __exit__(self, exc_type, exc_value, traceback):
        self._release()
