"""Verified offline Ollama bundle and an owned, loopback-only runtime process.

No downloads, installation, cloud endpoints or arbitrary executable configuration
are permitted at application runtime. Bundle preparation is a developer step.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import socket
import secrets
import subprocess
import time
import urllib.request
from .runtime_pins import RUNTIME_FILE_PINS

BUNDLE_SCHEMA = 1
MODEL = 'qwen3.5:0.8b'
MODEL_DIGEST = 'de63045f29755d4721c09d54c9b45c2dadb644f4fd7d604d4cac90d96049971c'
RUNTIME_VERSION = '0.40.21'
ARCHIVE_DIGESTS={'linux-x64':'cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b',
                 'windows-x64':'fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130'}
TEXT_CANDIDATES={'qwen3.5:4b':{
    'manifest':'d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04',
    'model':'a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50',
    'size':2648593216}}


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _safe_file(root, name):
    if not isinstance(name, str) or not name or '\\' in name:
        raise ValueError('Некорректный путь offline-комплекта')
    relative = Path(name)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Путь за пределами offline-комплекта')
    path = root / relative
    # Reject every symlink, including links that happen to stay inside the bundle.
    if any(p.is_symlink() for p in (path, *path.parents) if p != root.parent):
        raise ValueError('Символическая ссылка в offline-комплекте')
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Файл offline-комплекта отсутствует')
    return path


def verify_bundle(root, target=None):
    root = Path(root).resolve()
    manifest_path = root/'bundle.json'
    if not manifest_path.is_file() or manifest_path.stat().st_size > 1024*1024:
        raise ValueError('Нет манифеста offline-комплекта')
    data = json.loads(manifest_path.read_text(encoding='utf-8'))
    if data.get('schema') != BUNDLE_SCHEMA or data.get('runtime_version') != RUNTIME_VERSION:
        raise ValueError('Несовместимая версия offline-комплекта')
    expected_target = target or ('windows-x64' if os.name == 'nt' else 'linux-x64')
    if data.get('platform') != expected_target or platform.machine().lower() not in ('x86_64','amd64'):
        raise ValueError('Offline-комплект не соответствует платформе x64')
    if data.get('runtime_archive_sha256') != ARCHIVE_DIGESTS.get(expected_target):
        raise ValueError('Неизвестный источник runtime')
    runtime_pins=RUNTIME_FILE_PINS.get(expected_target)
    if not runtime_pins:
        raise ValueError('Для этой платформы ещё не подтверждены файлы официального runtime')
    if data.get('model') != MODEL or data.get('model_digest') != MODEL_DIGEST:
        raise ValueError('Модель offline-комплекта не закреплена')
    files = data.get('files')
    if not isinstance(files, list) or not files or len(files) > 10000:
        raise ValueError('Некорректный список файлов offline-комплекта')
    seen = set()
    for item in files:
        if not isinstance(item, dict) or set(item) != {'path','size','sha256'}:
            raise ValueError('Некорректная запись offline-комплекта')
        name = item['path']
        if name in seen:
            raise ValueError('Повтор файла offline-комплекта')
        seen.add(name)
        if name.startswith('runtime/') and runtime_pins.get(name)!=item['sha256']:
            raise ValueError('Runtime не соответствует закреплённым официальным файлам')
        path = _safe_file(root, name)
        if type(item['size']) is not int or path.stat().st_size != item['size'] or sha256(path) != item['sha256']:
            raise ValueError('Нарушена контрольная сумма offline-комплекта')
    executable = 'runtime/ollama.exe' if expected_target == 'windows-x64' else 'runtime/bin/ollama'
    required = {executable, 'licenses/ollama-LICENSE', 'licenses/model-LICENSE',
                'models/manifests/registry.ollama.ai/library/qwen3.5/0.8b'}
    if not required <= seen:
        raise ValueError('Offline-комплект неполон')
    if {name for name in seen if name.startswith('runtime/')} != set(runtime_pins):
        raise ValueError('Набор файлов официального runtime неполон')
    actual={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file() or p.is_symlink()}
    if actual != seen|{'bundle.json'}:
        raise ValueError('В offline-комплекте есть незарегистрированные файлы')
    if expected_target=='linux-x64' and not os.access(root/executable,os.X_OK):
        raise ValueError('Runtime не имеет права запуска')
    model_manifest = root/'models/manifests/registry.ollama.ai/library/qwen3.5/0.8b'
    if sha256(model_manifest) != MODEL_DIGEST:
        raise ValueError('Манифест модели не соответствует закреплённому digest')
    model_data = json.loads(model_manifest.read_text())
    for blob in [model_data['config'], *model_data['layers']]:
        digest = blob['digest']
        if not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}',digest):
            raise ValueError('Некорректный digest модели')
        name = 'models/blobs/'+digest.replace(':','-')
        if name not in seen:
            raise ValueError('Отсутствует blob модели')
        path = _safe_file(root,name)
        if path.stat().st_size != blob['size'] or sha256(path) != digest[7:]:
            raise ValueError('Повреждён blob модели')
    return data


def verify_text_candidate(root, model='qwen3.5:4b'):
    """A known text-only test candidate, separate from the fallback distribution.

    Missing projector is intentional and must never be advertised as vision.
    This check establishes exact downloaded inputs, not model quality.
    """
    if model not in TEXT_CANDIDATES: raise ValueError('Текстовая модель-кандидат не разрешена')
    pin=TEXT_CANDIDATES[model]
    root=Path(root).resolve()
    manifest=_safe_file(root,'manifest.json')
    if manifest.stat().st_size>1024*1024 or sha256(manifest)!=pin['manifest']:
        raise ValueError('Манифест текстовой модели не соответствует закреплённому digest')
    data=json.loads(manifest.read_text())
    required={'manifest.json'}
    model_path=None
    for item in [data['config'],*data['layers']]:
        if item.get('mediaType')=='application/vnd.ollama.image.projector': continue
        digest=item['digest']
        if not re.fullmatch(r'sha256:[0-9a-f]{64}',digest): raise ValueError('Некорректный digest модели')
        name=digest.replace(':','-');required.add(name)
        path=_safe_file(root,name)
        if path.stat().st_size!=item['size'] or sha256(path)!=digest[7:]:
            raise ValueError('Повреждён blob текстовой модели')
        if item.get('mediaType')=='application/vnd.ollama.image.model':
            if digest[7:]!=pin['model'] or item['size']!=pin['size']: raise ValueError('Неизвестные веса текстовой модели')
            model_path=path
    actual={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file() or p.is_symlink()}
    if actual!=required or model_path is None: raise ValueError('Неполный либо изменённый текстовый кандидат')
    return {'model':model,'model_path':model_path,'manifest_digest':pin['manifest'],
            'model_digest':pin['model'],'vision_available':False,'quality_accepted':False}


class BundledRuntime:
    """Own only the process we start. An unrelated Ollama process is never killed."""
    def __init__(self, bundle, state_dir, backend=None, candidate_dir=None):
        self.bundle = Path(bundle)
        self.state_dir = Path(state_dir)
        self.process = None
        self.log = None
        self.backend = backend or ('ollama' if os.name=='nt' else 'llama_cpp')
        if self.backend not in ('ollama','llama_cpp'): raise ValueError('Backend не разрешён')
        self.model = MODEL
        self.api_key = secrets.token_urlsafe(32) if self.backend=='llama_cpp' else None
        self.candidate_dir=Path(candidate_dir) if candidate_dir is not None else None
        if self.candidate_dir is not None:
            if self.backend!='llama_cpp': raise ValueError('Текстовый кандидат работает только через проверенный CPU runner')
            self.model='qwen3.5:4b'

    def start(self, timeout=30):
        if self.process is not None:
            raise RuntimeError('Локальный runtime уже запускался')
        data = verify_bundle(self.bundle)
        candidate=verify_text_candidate(self.candidate_dir,self.model) if self.candidate_dir is not None else None
        # Refuse to attach to an unverified external server on this port.
        port=11434 if self.backend=='ollama' else 11435
        with socket.socket() as probe:
            probe.settimeout(.3)
            if probe.connect_ex(('127.0.0.1',port)) == 0:
                raise RuntimeError('Порт локальной модели занят другим процессом')
        executable = self.bundle/('runtime/ollama.exe' if os.name=='nt' else 'runtime/bin/ollama')
        args=[str(executable.resolve()),'serve']
        if self.backend=='llama_cpp':
            runner='runtime/lib/ollama/llama-server.exe' if os.name=='nt' else 'runtime/lib/ollama/llama-server'
            model=self.bundle/'models/blobs/sha256-889ea3b9143cdc32146c7d530ce5f3d452ec18069086f6f4167ce9ae72a9691f'
            if candidate: model=candidate['model_path']
            executable=_safe_file(self.bundle.resolve(),runner)
            args=[str(executable.resolve()),'-m',str(model.resolve()),'--host','127.0.0.1','--port',str(port),
                  '--ctx-size','4096','--parallel','1','--threads','2','--no-webui','--reasoning','off',
                  '--alias',self.model,'--cors-origins','http://127.0.0.1','--no-cors-credentials']
        self.state_dir.mkdir(parents=True,exist_ok=True)
        (self.state_dir/'tmp').mkdir(exist_ok=True)
        # Do not forward unrelated service credentials or dynamic-loader overrides
        # from the desktop process to an inference child.
        safe_environment={'PATH','SystemRoot','SYSTEMROOT','WINDIR','TEMP','TMP',
                          'LOCALAPPDATA','APPDATA','USERPROFILE','HOMEDRIVE','HOMEPATH','HOME',
                          'LANG','LC_ALL','LC_CTYPE','NUMBER_OF_PROCESSORS'}
        env = {key:value for key,value in os.environ.items() if key in safe_environment}
        env.update({'OLLAMA_HOST':'127.0.0.1:11434','OLLAMA_MODELS':str((self.bundle/'models').resolve()),
                    'OLLAMA_NO_CLOUD':'1','OLLAMA_NUM_PARALLEL':'1','OLLAMA_MAX_LOADED_MODELS':'1',
                    'OLLAMA_CONTEXT_LENGTH':'4096','OLLAMA_KEEP_ALIVE':'5m',
                    'OLLAMA_TMPDIR':str((self.state_dir/'tmp').resolve())})
        if self.api_key: env['LLAMA_API_KEY']=self.api_key
        self.log = (self.state_dir/'ollama.log').open('ab')
        try:
            self.process = subprocess.Popen(args,env=env,
                stdout=self.log,stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self,*args,**kwargs): return None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
            deadline=time.monotonic()+timeout
            while time.monotonic()<deadline:
                if self.process.poll() is not None:
                    raise RuntimeError('Локальный runtime завершился при запуске')
                try:
                    endpoint=f'http://127.0.0.1:{port}'+('/api/version' if self.backend=='ollama' else '/health')
                    request=urllib.request.Request(endpoint)
                    if self.api_key: request.add_header('Authorization','Bearer '+self.api_key)
                    with opener.open(request,timeout=1) as response:
                        version=json.loads(response.read(4096))
                    if self.backend=='ollama' and version.get('version') != data['runtime_version']:
                        raise RuntimeError('Версия локального сервера отличается от комплекта')
                    if self.backend=='llama_cpp' and version.get('status')!='ok': continue
                    if self.process.poll() is not None: raise RuntimeError('Локальный runtime завершился')
                    data['backend']=self.backend
                    if candidate:
                        data['model']=self.model
                        data['text_candidate_manifest_digest']=candidate['manifest_digest']
                        data['vision_available']=False
                    return data
                except (OSError,ValueError):
                    time.sleep(.1)
            raise RuntimeError('Истёк срок запуска локального runtime')
        except BaseException:
            self.stop()
            raise

    def stop(self, timeout=10):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try: self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                # This is strictly our own Popen child, never a process discovered by name.
                self.process.kill(); self.process.wait(timeout=5)
        if self.log is not None:
            self.log.close()
            self.log=None
