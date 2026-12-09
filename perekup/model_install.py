"""Explicit, resumable installation of a pinned local Windows text-model candidate.

This module never installs Python, executes a downloaded setup, buys services or
starts inference as a side effect of installation. Model quality acceptance is
separate from artifact integrity and is deliberately false for this candidate.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import secrets
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from .model_bundle import (ARCHIVE_DIGESTS, RUNTIME_VERSION, TEXT_CANDIDATES,
                           sha256, verify_text_candidate)
from .runtime_pins import RUNTIME_FILE_PINS

MODEL = 'qwen3.5:4b'
RUNTIME_BYTES = 1742541101
RUNTIME_UNPACKED_BYTES = 2398723599
RUNTIME_URL = f'https://github.com/ollama/ollama/releases/download/v{RUNTIME_VERSION}/ollama-windows-amd64.zip'
REGISTRY = 'https://registry.ollama.ai/v2/library/qwen3.5/'
RUNTIME_LICENSE_URL = f'https://raw.githubusercontent.com/ollama/ollama/v{RUNTIME_VERSION}/LICENSE'
RUNTIME_LICENSE_SHA = '5934ed2ce0d15154bcdb9c85203210abac0da4314af34081e36df4599f90b226'
MODEL_LICENSE_SHA = '50cbab8a892c5f2993b8c7351a99182507472def3b1374558308605d99b86b32'
MIN_RAM = 8 * 1024**3
RECOMMENDED_RAM = 16 * 1024**3
RESERVE_BYTES = 500 * 1024**2
# Metadata/license files are tiny, but reserve a full MiB for their pinned sizes.
INSTALLED_BYTES = RUNTIME_UNPACKED_BYTES + TEXT_CANDIDATES[MODEL]['size'] + 1024**2
PEAK_BYTES = max(RUNTIME_BYTES + RUNTIME_UNPACKED_BYTES, INSTALLED_BYTES) + RESERVE_BYTES
_PRODUCT = 'PEREKUP-AI-PRO-local-model'


class ModelInstallError(RuntimeError):
    pass


class InstallCancelled(ModelInstallError):
    pass


@dataclass(frozen=True)
class InstallPlan:
    supported_platform: bool
    physical_ram_bytes: int | None
    free_disk_bytes: int
    required_free_bytes: int
    installed_bytes: int
    download_bytes: int
    can_install: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    model: str = MODEL
    quality_accepted: bool = False
    vision_available: bool = False


@dataclass(frozen=True)
class InstalledModel:
    install_dir: Path
    runtime_dir: Path
    model_dir: Path
    runner: Path
    weights: Path
    model: str = MODEL
    backend: str = 'llama_cpp'
    quality_accepted: bool = False
    vision_available: bool = False


@dataclass(frozen=True)
class InstallProgress:
    phase: str
    item: str
    completed: int = 0
    total: int = 0
    resumed: bool = False


@dataclass(frozen=True)
class _Download:
    name: str
    url: str
    digest: str
    size: int | None
    max_bytes: int = 2 * 1024**2


def _cancel(event):
    if event is not None and event.is_set():
        raise InstallCancelled('Установка локальной модели отменена; проверенные загрузки сохранены')


def _windows_x64():
    return os.name == 'nt' and platform.machine().lower() in ('amd64', 'x86_64')


def _ram_bytes():
    if os.name == 'nt':
        import ctypes
        class Status(ctypes.Structure):
            _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong),
                        ('total', ctypes.c_ulonglong), ('available', ctypes.c_ulonglong),
                        ('page_total', ctypes.c_ulonglong), ('page_available', ctypes.c_ulonglong),
                        ('virtual_total', ctypes.c_ulonglong), ('virtual_available', ctypes.c_ulonglong),
                        ('extended_available', ctypes.c_ulonglong)]
        status = Status(); status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.total)
        return None
    try:
        match = re.search(r'^MemTotal:\s+(\d+) kB', Path('/proc/meminfo').read_text(), re.M)
        return int(match.group(1))*1024 if match else None
    except OSError:
        return None


def _no_symlink(path):
    path = Path(path).absolute()
    if any(part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction())
           for part in (path, *path.parents)):
        raise ModelInstallError('Папка локальной модели содержит символическую ссылку')
    if path.is_file() and path.stat().st_nlink > 1:
        raise ModelInstallError('Файл установки имеет внешнюю жёсткую ссылку')
    return path


def _json_write(path, data):
    temp = path.with_name(path.name + '.tmp')
    _no_symlink(path); _no_symlink(temp)
    try:
        with temp.open('w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _safe_relative(name):
    if not isinstance(name, str) or not name or '\\' in name or ':' in name:
        raise ModelInstallError('Недопустимый путь в архиве runtime')
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or any(p.endswith((' ', '.')) for p in path.parts):
        raise ModelInstallError('Недопустимый путь в архиве runtime')
    return path


def _official_url(url):
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ''
    allowed = host in ('github.com', 'raw.githubusercontent.com', 'registry.ollama.ai',
                       'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
                       'cdn.ollama.com') or host.endswith('.r2.cloudflarestorage.com')
    if (parsed.scheme != 'https' or parsed.username or parsed.password or
            parsed.port not in (None, 443) or parsed.fragment or not allowed):
        raise ModelInstallError('Загрузка разрешена только с закреплённых официальных источников')
    return url


class _OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _official_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _OfficialRedirect())


def _resume_validator(headers):
    value = headers.get('ETag') or headers.get('Last-Modified')
    if (isinstance(value, str) and 0 < len(value) <= 512 and
            not any(c in value for c in '\r\n') and not value.startswith('W/')):
        return value
    return None


@contextmanager
def _install_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    handle = _no_symlink(root/'model-install.lock').open('a+b')
    os.set_inheritable(handle.fileno(), False)
    try:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0, 2)
                if handle.tell() == 0: handle.write(b'\0'); handle.flush()
                handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ModelInstallError('Другая установка локальной модели уже выполняется') from None
        yield
    finally:
        handle.close()


def _verify_runtime(root):
    pins = RUNTIME_FILE_PINS.get('windows-x64')
    if not pins:
        raise ModelInstallError('Файлы официального Windows runtime ещё не закреплены')
    root = _no_symlink(root)
    actual = {p.relative_to(root).as_posix() for p in (root/'runtime').rglob('*')
              if p.is_file() or p.is_symlink()}
    if actual != set(pins):
        raise ModelInstallError('Набор файлов локального runtime неполон или изменён')
    for name, digest in pins.items():
        path = _no_symlink(root/name)
        if not path.is_file() or sha256(path) != digest:
            raise ModelInstallError('Контрольная сумма локального runtime не совпадает')


def verify_install(path):
    root = _no_symlink(path)
    try:
        meta_path = root/'install.json'
        if meta_path.stat().st_size > 65536:
            raise ValueError('oversized installation metadata')
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        expected = {'schema': 1, 'product': _PRODUCT, 'platform': 'windows-x64',
                    'runtime_version': RUNTIME_VERSION, 'model': MODEL,
                    'manifest_sha256': TEXT_CANDIDATES[MODEL]['manifest'],
                    'quality_accepted': False, 'vision_available': False}
        if meta != expected:
            raise ValueError('unrecognized installation metadata')
        _verify_runtime(root)
        candidate = verify_text_candidate(root/'text-model', MODEL)
        for name, digest in [('ollama-LICENSE', RUNTIME_LICENSE_SHA), ('model-LICENSE', MODEL_LICENSE_SHA)]:
            license_path = _no_symlink(root/'licenses'/name)
            if not license_path.is_file() or sha256(license_path) != digest:
                raise ValueError('license is missing or changed')
        actual = {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file() or p.is_symlink()}
        expected_files = set(RUNTIME_FILE_PINS['windows-x64']) | {
            'install.json', 'licenses/ollama-LICENSE', 'licenses/model-LICENSE'}
        expected_files |= {'text-model/'+p.relative_to(root/'text-model').as_posix()
                           for p in (root/'text-model').rglob('*') if p.is_file()}
        if actual != expected_files:
            raise ValueError('unexpected installation files')
        runner = _no_symlink(root/'runtime/lib/ollama/llama-server.exe')
        if not runner.is_file(): raise ValueError('verified runner missing')
        return InstalledModel(root, root/'runtime', root/'text-model', runner, candidate['model_path'])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ModelInstallError('Локальная установка модели неполна или повреждена') from None


class ModelInstaller:
    """Construct in the UI, inspect plan, then explicitly call install in a worker.

    No download happens in construction or plan(). Installation and cancellation
    do not erase the old valid installation or database. Progress is callback-only.
    """
    def __init__(self, data_dir):
        self.data_dir = _no_symlink(data_dir)
        self.destination = self.data_dir/'local-model'
        self.stage = self.data_dir/'.local-model-staging'
        self.cache = self.data_dir/'.local-model-cache'
        self.previous = self.data_dir/'.local-model-previous'

    def plan(self):
        probe = self.data_dir
        while not probe.exists(): probe = probe.parent
        free = shutil.disk_usage(probe).free
        reusable = 0
        for directory in (self.stage, self.cache):
            try:
                marker = directory/'owner.json'
                if marker.stat().st_size > 4096 or json.loads(marker.read_text()) != {'schema': 1, 'product': _PRODUCT}:
                    continue
                for item in directory.rglob('*'):
                    if item.is_file() and not item.is_symlink():
                        reusable += item.stat().st_size
            except (OSError, ValueError):
                continue
        # Already allocated resumable bytes reduce additional space needed. Every
        # byte is still hashed before use, and every write enforces the reserve.
        required_free = max(RESERVE_BYTES, PEAK_BYTES-min(reusable, INSTALLED_BYTES))
        memory = _ram_bytes()
        blockers = []
        if not _windows_x64(): blockers.append('Установка предназначена для Windows 10/11 x64')
        if memory is None: blockers.append('Не удалось определить доступную физическую память')
        elif memory < MIN_RAM: blockers.append('Для текстовой модели требуется минимум 8 ГиБ RAM')
        # Count safely reusable bytes in our own cache/staging only for display;
        # capacity requirement remains conservative before any mutation.
        if free < required_free: blockers.append('Недостаточно места для runtime, модели и резерва 500 МиБ')
        warnings = ['Модель 4B — проверенный по файлам кандидат; качество переговоров не принято',
                    'Это текстовая модель; распознавание голоса и анализ фото не входят в установку']
        if memory is not None and memory < RECOMMENDED_RAM:
            warnings.append('Рекомендуется 16 ГиБ RAM; скорость на CPU зависит от оборудования')
        return InstallPlan(_windows_x64(), memory, free, required_free, INSTALLED_BYTES,
                           RUNTIME_BYTES+TEXT_CANDIDATES[MODEL]['size']+1024**2,
                           not blockers, tuple(blockers), tuple(warnings))

    def _emit(self, callback, phase, item, completed=0, total=0, resumed=False):
        if callback: callback(InstallProgress(phase, item, completed, total, resumed))

    def _owned_directory(self, path):
        _no_symlink(path)
        marker = path/'owner.json'
        identity = {'schema': 1, 'product': _PRODUCT}
        if path.exists():
            try:
                if marker.stat().st_size > 4096 or json.loads(marker.read_text()) != identity:
                    raise ValueError('unrecognized staging owner')
            except (OSError, ValueError):
                raise ModelInstallError('Служебная папка установки не распознана; данные не изменены') from None
        else:
            path.mkdir(parents=True)
            _json_write(marker, identity)

    def _download(self, spec, event, progress):
        _cancel(event); _official_url(spec.url)
        final = _no_symlink(self.cache/spec.name)
        partial = _no_symlink(final.with_name(final.name+'.partial'))
        meta_path = _no_symlink(final.with_name(final.name+'.resume.json'))
        if final.exists():
            if ((spec.size is None or final.stat().st_size == spec.size) and
                    final.stat().st_size <= (spec.size or spec.max_bytes) and sha256(final) == spec.digest):
                self._emit(progress, 'cached', spec.name, final.stat().st_size, spec.size or 0, True)
                return final
            raise ModelInstallError('Сохранённая загрузка повреждена; автоматическая замена запрещена')
        resume = None
        if partial.exists():
            try:
                if meta_path.stat().st_size > 4096: raise ValueError('resume metadata too large')
                resume = json.loads(meta_path.read_text())
                if resume.get('sha256') != spec.digest or resume.get('size') != spec.size:
                    raise ValueError('different download')
            except (OSError, ValueError, AttributeError):
                raise ModelInstallError('Не удалось безопасно продолжить прежнюю загрузку') from None
        start = partial.stat().st_size if partial.exists() else 0
        limit = spec.size if spec.size is not None else spec.max_bytes
        if start > limit: raise ModelInstallError('Частичная загрузка превышает закреплённый размер')
        if start == spec.size:
            if sha256(partial) != spec.digest: raise ModelInstallError('Контрольная сумма загрузки не совпадает')
            os.replace(partial, final); meta_path.unlink(missing_ok=True)
            return final
        if spec.size is None:
            # Tiny manifests/licenses have a hash and upper limit, but no pinned
            # HTTP length. Restart them; Range continuation is for fixed-size blobs.
            start = 0
        headers = {'Accept-Encoding': 'identity'}
        if start:
            headers['Range'] = f'bytes={start}-'
            validator = resume.get('validator') if resume else None
            if isinstance(validator, str) and len(validator) <= 512 and not any(c in validator for c in '\r\n'):
                headers['If-Range'] = validator
        request = urllib.request.Request(spec.url, headers=headers)
        try:
            response = _opener().open(request, timeout=20)
        except Exception:
            raise ModelInstallError('Не удалось открыть официальную загрузку; повторите позже') from None
        with response:
            status = response.getcode()
            if status == 206:
                match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                if (not start or not match or int(match[1]) != start or int(match[3]) != spec.size or
                        int(match[2]) != spec.size-1):
                    raise ModelInstallError('Сервер вернул неверный диапазон продолжения загрузки')
            elif status == 200:
                start = 0
            else:
                raise ModelInstallError('Официальный источник вернул неподходящий ответ')
            length = response.headers.get('Content-Length')
            if length is not None:
                try: declared = int(length)
                except ValueError: raise ModelInstallError('Некорректный размер ответа загрузки') from None
                if declared < 0 or declared > limit-start or (spec.size is not None and declared != spec.size-start):
                    raise ModelInstallError('Размер ответа не совпадает с закреплённым файлом')
            _json_write(meta_path, {'sha256': spec.digest, 'size': spec.size,
                                    'validator': _resume_validator(response.headers)})
            count = start
            try:
                with partial.open('ab' if start else 'wb') as stream:
                    while True:
                        _cancel(event)
                        chunk = response.read(1024*1024)
                        if not chunk: break
                        if count+len(chunk) > limit:
                            raise ModelInstallError('Загрузка превышает закреплённый размер')
                        if shutil.disk_usage(self.cache).free < len(chunk)+RESERVE_BYTES:
                            raise ModelInstallError('Во время загрузки закончилось свободное место')
                        stream.write(chunk); count += len(chunk)
                        self._emit(progress, 'download', spec.name, count, spec.size or 0, bool(start))
                    stream.flush(); os.fsync(stream.fileno())
            except (InstallCancelled, ModelInstallError): raise
            except Exception:
                raise ModelInstallError('Загрузка прервана; её можно безопасно продолжить') from None
        if spec.size is not None and count != spec.size:
            raise ModelInstallError('Получена только часть файла; повторите для продолжения')
        _cancel(event)
        if sha256(partial) != spec.digest:
            # Keep evidence for explicit user repair, never install corrupt bytes.
            raise ModelInstallError('Контрольная сумма официальной загрузки не совпадает')
        os.replace(partial, final); meta_path.unlink(missing_ok=True)
        return final

    def _extract_runtime(self, archive, event, progress):
        pins = RUNTIME_FILE_PINS['windows-x64']
        with zipfile.ZipFile(archive) as source:
            entries = {}
            for entry in source.infolist():
                relative = _safe_relative(entry.filename)
                if entry.is_dir(): continue
                if (entry.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ModelInstallError('Символическая ссылка в архиве runtime')
                name = 'runtime/'+str(relative)
                if name in entries or name not in pins:
                    raise ModelInstallError('Неожиданный файл в официальном runtime')
                entries[name] = entry
            if set(entries) != set(pins) or sum(e.file_size for e in entries.values()) != RUNTIME_UNPACKED_BYTES:
                raise ModelInstallError('Архив runtime неполон или отличается от закреплённой версии')
            for index, (name, entry) in enumerate(entries.items()):
                _cancel(event)
                target = _no_symlink(self.stage/name)
                temp = _no_symlink(target.with_name(target.name+'.extracting'))
                if target.is_file() and sha256(target) == pins[name]:
                    temp.unlink(missing_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                h = hashlib.sha256(); count = 0
                try:
                    with source.open(entry) as compressed, temp.open('wb') as stream:
                        while chunk := compressed.read(1024*1024):
                            _cancel(event); count += len(chunk)
                            if count > entry.file_size: raise ModelInstallError('Распакованный файл превышает ожидаемый размер')
                            if shutil.disk_usage(self.stage).free < len(chunk)+RESERVE_BYTES:
                                raise ModelInstallError('Недостаточно места для распаковки runtime')
                            h.update(chunk); stream.write(chunk)
                        stream.flush(); os.fsync(stream.fileno())
                    if count != entry.file_size or h.hexdigest() != pins[name]:
                        raise ModelInstallError('Распакованный runtime не соответствует официальным файлам')
                    os.replace(temp, target)
                finally: temp.unlink(missing_ok=True)
                self._emit(progress, 'extract', name, index+1, len(entries))

    def install(self, cancel_event=None, progress=None):
        with _install_lock(self.data_dir):
            _cancel(cancel_event)
            if self.destination.exists():
                existing = verify_install(self.destination)
                self._emit(progress, 'ready', MODEL)
                return existing
            if self.previous.exists():
                verify_install(self.previous)
                os.replace(self.previous, self.destination)
                return verify_install(self.destination)
            if self.stage.exists() and not (self.stage/'owner.json').exists():
                # Crash after final verification/marker removal but before rename.
                verify_install(self.stage)
                os.replace(self.stage, self.destination)
                return verify_install(self.destination)
            plan = self.plan()
            if not plan.can_install: raise ModelInstallError('; '.join(plan.blockers))
            self._owned_directory(self.cache)
            self._owned_directory(self.stage)
            self._emit(progress, 'verify', 'runtime')
            archive = self.cache/'windows-runtime.zip'
            try:
                _verify_runtime(self.stage)
            except ModelInstallError:
                archive = self._download(_Download('windows-runtime.zip', RUNTIME_URL,
                    ARCHIVE_DIGESTS['windows-x64'], RUNTIME_BYTES), cancel_event, progress)
                self._extract_runtime(archive, cancel_event, progress)
                _verify_runtime(self.stage)
            # Runtime archive is disposable only after every extracted file verifies.
            archive.unlink(missing_ok=True)
            manifest = self._download(_Download('model-manifest.json', REGISTRY+'manifests/4b',
                TEXT_CANDIDATES[MODEL]['manifest'], None), cancel_event, progress)
            model_data = json.loads(manifest.read_text())
            candidate = self.stage/'text-model'; candidate.mkdir(exist_ok=True)
            shutil.copyfile(manifest, candidate/'manifest.json')
            for blob in [model_data['config'], *model_data['layers']]:
                if blob.get('mediaType') == 'application/vnd.ollama.image.projector': continue
                digest = blob['digest']
                if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest): raise ModelInstallError('Некорректный digest модели')
                name = digest.replace(':', '-')
                target = _no_symlink(candidate/name)
                if target.is_file() and target.stat().st_size == blob['size'] and sha256(target) == digest[7:]:
                    continue
                downloaded = self._download(_Download(name, REGISTRY+'blobs/'+digest,
                    digest[7:], blob['size']), cancel_event, progress)
                # Move on the same volume; no second 2.65GB model copy is required.
                os.replace(downloaded, target)
            self._emit(progress, 'verify', MODEL)
            verify_text_candidate(candidate, MODEL)
            runtime_license = self._download(_Download('ollama-LICENSE', RUNTIME_LICENSE_URL,
                RUNTIME_LICENSE_SHA, None), cancel_event, progress)
            licenses = self.stage/'licenses'; licenses.mkdir(exist_ok=True)
            shutil.copyfile(runtime_license, licenses/'ollama-LICENSE')
            shutil.copyfile(candidate/('sha256-'+MODEL_LICENSE_SHA), licenses/'model-LICENSE')
            meta = {'schema': 1, 'product': _PRODUCT, 'platform': 'windows-x64',
                    'runtime_version': RUNTIME_VERSION, 'model': MODEL,
                    'manifest_sha256': TEXT_CANDIDATES[MODEL]['manifest'],
                    'quality_accepted': False, 'vision_available': False}
            _json_write(self.stage/'install.json', meta)
            _cancel(cancel_event)
            (self.stage/'owner.json').unlink()
            try:
                verify_install(self.stage)
                os.replace(self.stage, self.destination)
            except BaseException:
                if self.stage.exists(): _json_write(self.stage/'owner.json', {'schema': 1, 'product': _PRODUCT})
                raise
            self._emit(progress, 'ready', MODEL)
            return verify_install(self.destination)


class VerifiedModelRuntime:
    """Launch only the pinned installed text runner; no download or silent fallback."""
    model = MODEL
    backend = 'llama_cpp'

    def __init__(self, install_dir, work_dir):
        self.install_dir = Path(install_dir)
        self.work_dir = _no_symlink(work_dir)
        self.api_key = secrets.token_urlsafe(32)
        self.process = None
        self.log = None

    def start(self, timeout=45):
        if not _windows_x64(): raise ModelInstallError('Этот локальный runtime предназначен для Windows x64')
        if self.process is not None: raise ModelInstallError('Локальный runtime уже запускался')
        installed = verify_install(self.install_dir)
        with socket.socket() as probe:
            probe.settimeout(.3)
            if probe.connect_ex(('127.0.0.1', 11435)) == 0:
                raise ModelInstallError('Порт локальной модели уже занят другим процессом')
        self.work_dir.mkdir(parents=True, exist_ok=True)
        env_keys = {'PATH','SystemRoot','SYSTEMROOT','WINDIR','TEMP','TMP','LOCALAPPDATA',
                    'APPDATA','USERPROFILE','HOMEDRIVE','HOMEPATH','HOME','LANG','LC_ALL',
                    'LC_CTYPE','NUMBER_OF_PROCESSORS'}
        env = {key:value for key,value in os.environ.items() if key in env_keys}
        env.update({'LLAMA_API_KEY': self.api_key, 'OLLAMA_NO_CLOUD': '1'})
        args = [str(installed.runner), '-m', str(installed.weights), '--alias', MODEL,
                '--host', '127.0.0.1', '--port', '11435', '--ctx-size', '4096',
                '--parallel', '1', '--threads', str(min(4, os.cpu_count() or 2)),
                '--no-webui', '--reasoning', 'off', '--cors-origins', 'http://127.0.0.1',
                '--no-cors-credentials']
        self.log = _no_symlink(self.work_dir/'model-runtime.log').open('ab')
        try:
            self.process = subprocess.Popen(args, env=env, stdout=self.log, stderr=subprocess.STDOUT,
                                            cwd=installed.runner.parent,
                                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            from .llm import NoRedirect
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            deadline = time.monotonic()+timeout
            while time.monotonic() < deadline:
                if self.process.poll() is not None: raise ModelInstallError('Локальный runtime завершился при запуске')
                request = urllib.request.Request('http://127.0.0.1:11435/health',
                                                headers={'Authorization': 'Bearer '+self.api_key})
                try:
                    with opener.open(request, timeout=1) as response:
                        status = json.loads(response.read(4096))
                    if status.get('status') == 'ok' and self.process.poll() is None: return installed
                except (OSError, ValueError): pass
                time.sleep(.1)
            raise ModelInstallError('Превышено время запуска локальной модели')
        except BaseException:
            self.stop(); raise

    def stop(self, timeout=10):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try: self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.process.kill(); self.process.wait(timeout=5)
        if self.log is not None:
            self.log.close(); self.log = None
