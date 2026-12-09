"""Current-user Windows DPAPI vault; no plaintext or cross-platform fallback.

Each entry is an independent encrypted, atomically replaced file. Credentials
must be entered locally, never passed through logs or model prompts. DPAPI binds
entries to the current Windows user (normally also this machine). A backup moved
to another Windows profile needs account reconnection, not silent replacement.

API verified against Microsoft's CryptProtectData / CryptUnprotectData reference:
https://learn.microsoft.com/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata
"""
import ctypes
import json
import os
from pathlib import Path
import re
import stat
import tempfile

MAX_PLAINTEXT = 64 * 1024
MAX_BLOB = 256 * 1024
_MAGIC = b'PEREKUP-DPAPI\x00\x01'
_NAME = re.compile(r'[a-z][a-z0-9_-]{0,47}')
_ERROR = 'Не удалось прочитать защищённые настройки. Подключите аккаунт заново в приложении.'
_UNAVAILABLE = 'Защищённое сохранение доступно только через DPAPI текущего пользователя Windows.'


def _available():
    return os.name == 'nt' and hasattr(ctypes, 'WinDLL')


def _crypt(data, entropy, *, decrypt):
    if not _available():
        raise ValueError(_UNAVAILABLE)
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    incoming = ctypes.create_string_buffer(data)
    extra = ctypes.create_string_buffer(entropy)
    source = Blob(len(data), ctypes.cast(incoming, ctypes.POINTER(ctypes.c_ubyte)))
    salt = Blob(len(entropy), ctypes.cast(extra, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    kernel = None
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        crypto = ctypes.WinDLL('crypt32', use_last_error=True)
        function = crypto.CryptUnprotectData if decrypt else crypto.CryptProtectData
        function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        function.restype = wintypes.BOOL
        # CRYPTPROTECT_UI_FORBIDDEN; deliberately NOT CRYPTPROTECT_LOCAL_MACHINE.
        if not function(ctypes.byref(source), None, ctypes.byref(salt), None,
                        None, 1, ctypes.byref(output)):
            raise ValueError(_ERROR)
        if not output.data or output.size > MAX_BLOB:
            raise ValueError(_ERROR)
        return ctypes.string_at(output.data, output.size)
    finally:
        # Erase native buffers before releasing them. Python dict/bytes objects
        # returned to the caller still follow normal Python memory lifetimes.
        ctypes.memset(incoming, 0, ctypes.sizeof(incoming))
        ctypes.memset(extra, 0, ctypes.sizeof(extra))
        if output.data and kernel is not None:
            ctypes.memset(output.data, 0, output.size)
            kernel.LocalFree(ctypes.cast(output.data, ctypes.c_void_p))


def _protect(data, entropy):
    return _crypt(data, entropy, decrypt=False)


def _unprotect(data, entropy):
    return _crypt(data, entropy, decrypt=True)


class SecretVault:
    def __init__(self, path):
        self.path = Path(path)

    @property
    def available(self):
        return _available()

    def _entry(self, name):
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError('Некорректное имя защищённых настроек')
        return self.path / (name + '.dpapi')

    @staticmethod
    def _entropy(name):
        return ('PEREKUP-AI-PRO/credentials/v1/' + name).encode('ascii')

    def _check_root(self):
        # Do not change permissions. Refuse links/reparse points rather than
        # redirecting credential storage to another directory or file.
        for entry in (self.path, *self.path.parents):
            if entry.is_symlink():
                raise ValueError(_ERROR)
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError(_ERROR)
        if self.path.exists() and not self.path.is_dir():
            raise ValueError(_ERROR)

    def save(self, name, value):
        destination = self._entry(name)
        if not self.available:
            raise ValueError(_UNAVAILABLE)
        if type(value) is not dict:
            raise ValueError('Защищённые настройки должны быть объектом')
        try:
            raw = json.dumps({'version': 1, 'name': name, 'value': value},
                             ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
            if len(raw) > MAX_PLAINTEXT:
                raise ValueError()
            protected = _protect(raw, self._entropy(name))
            if not isinstance(protected, bytes) or not protected or len(protected) > MAX_BLOB:
                raise ValueError()
            self._check_root()
            self.path.mkdir(parents=True, exist_ok=True)
            if destination.is_symlink():
                raise ValueError()
            temporary = None
            try:
                # mkstemp opens a writable handle; fsync on a read-only handle
                # fails on native Windows. Only encrypted bytes reach disk.
                handle, temporary = tempfile.mkstemp(prefix='.vault-', dir=self.path)
                with os.fdopen(handle, 'wb') as output:
                    output.write(_MAGIC + protected)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, destination)
            finally:
                if temporary is not None:
                    Path(temporary).unlink(missing_ok=True)
        except Exception:
            raise ValueError('Не удалось сохранить защищённые настройки.') from None

    def load(self, name):
        entry = self._entry(name)
        try:
            self._check_root()
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            return None
        except Exception:
            raise ValueError(_ERROR) from None
        if not self.available:
            raise ValueError(_UNAVAILABLE)
        try:
            if (not stat.S_ISREG(info.st_mode) or entry.is_symlink()
                    or getattr(info, 'st_file_attributes', 0) & 0x400
                    or info.st_size > len(_MAGIC) + MAX_BLOB):
                raise ValueError()
            with entry.open('rb') as source:
                blob = source.read(len(_MAGIC) + MAX_BLOB + 1)
            if not blob.startswith(_MAGIC) or not len(_MAGIC) < len(blob) <= len(_MAGIC) + MAX_BLOB:
                raise ValueError()
            raw = _unprotect(blob[len(_MAGIC):], self._entropy(name))
            if not isinstance(raw, bytes) or len(raw) > MAX_PLAINTEXT:
                raise ValueError()
            record = json.loads(raw)
            if (type(record) is not dict or set(record) != {'version', 'name', 'value'}
                    or type(record['version']) is not int or record['version'] != 1
                    or record['name'] != name or type(record['value']) is not dict):
                raise ValueError()
            return record['value']
        except Exception:
            raise ValueError(_ERROR) from None

    def delete(self, name):
        entry = self._entry(name)
        try:
            self._check_root()
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            return False
        except Exception:
            raise ValueError(_ERROR) from None
        try:
            if not stat.S_ISREG(info.st_mode) or entry.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError()
            entry.unlink()
            return True
        except Exception:
            raise ValueError('Не удалось удалить защищённую запись') from None
