"""Tiny synthetic upstream artifacts; these tests do not attest Windows inference."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile

from perekup import model_install as install
from perekup import model_bundle


def digest(raw): return hashlib.sha256(raw).hexdigest()


class Response:
    def __init__(self, body, status=200, headers=None, interrupt=False):
        self.body=io.BytesIO(body); self.status=status; self.interrupt=interrupt; self.reads=0
        self.headers={'Content-Length':str(len(body)), 'ETag':'"official-fixture"'}
        if headers:self.headers.update(headers)
    def __enter__(self):return self
    def __exit__(self,*args):self.body.close()
    def getcode(self):return self.status
    def read(self,size=-1):
        self.reads+=1
        if self.interrupt:
            if self.reads>1:raise OSError('synthetic network loss, no real request')
            return self.body.read(max(1,len(self.body.getvalue())//2))
        return self.body.read(size)


class Upstream:
    def __init__(self, bodies):
        self.bodies=bodies;self.requests=[];self.interrupt_url=None;self.bad_range=False
    def open(self, request, timeout=0):
        self.requests.append(request)
        body=self.bodies[request.full_url]
        start=request.get_header('Range')
        if start:
            offset=int(start.split('=')[1].split('-')[0]);actual=offset+1 if self.bad_range else offset
            return Response(body[offset:],206,{'Content-Range':f'bytes {actual}-{len(body)-1}/{len(body)}'})
        interrupted=self.interrupt_url==request.full_url
        if interrupted:self.interrupt_url=None
        return Response(body,interrupt=interrupted)


class ModelInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.installer=install.ModelInstaller(self.root/'data')
        self.runtime_files={'runtime/ollama.exe':b'fixture runtime, not executable',
                            'runtime/lib/ollama/llama-server.exe':b'fixture runner, not executable'}
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as zipped:
            for name,body in self.runtime_files.items():zipped.writestr(name[len('runtime/'):],body)
        archive=buffer.getvalue();config=b'{}';weights=b'fixture model weights for resume scenarios';model_license=b'Apache fixture';runtime_license=b'MIT fixture'
        self.model_blob='sha256:'+digest(weights)
        self.manifest={'config':{'digest':'sha256:'+digest(config),'size':len(config)},'layers':[
            {'mediaType':'application/vnd.ollama.image.model','digest':self.model_blob,'size':len(weights)},
            {'mediaType':'application/vnd.ollama.image.license','digest':'sha256:'+digest(model_license),'size':len(model_license)}]}
        raw=json.dumps(self.manifest).encode()
        candidates={install.MODEL:{'manifest':digest(raw),'model':digest(weights),'size':len(weights)}}
        pins={'windows-x64':{name:digest(body) for name,body in self.runtime_files.items()}}
        self.bodies={install.RUNTIME_URL:archive,install.REGISTRY+'manifests/4b':raw,
                     install.REGISTRY+'blobs/sha256:'+digest(config):config,
                     install.REGISTRY+'blobs/'+self.model_blob:weights,
                     install.REGISTRY+'blobs/sha256:'+digest(model_license):model_license,
                     install.RUNTIME_LICENSE_URL:runtime_license}
        self.upstream=Upstream(self.bodies)
        changes=[patch.object(install,'_windows_x64',return_value=True),
                 patch.object(install,'_ram_bytes',return_value=16*1024**3),
                 patch.object(install,'PEAK_BYTES',install.RESERVE_BYTES+1024**2),
                 patch.object(install,'RUNTIME_BYTES',len(archive)),
                 patch.object(install,'RUNTIME_UNPACKED_BYTES',sum(map(len,self.runtime_files.values()))),
                 patch.object(install,'ARCHIVE_DIGESTS',{'windows-x64':digest(archive)}),
                 patch.object(install,'TEXT_CANDIDATES',candidates),
                 patch.object(model_bundle,'TEXT_CANDIDATES',candidates),
                 patch.object(install,'RUNTIME_FILE_PINS',pins),
                 patch.object(install,'RUNTIME_LICENSE_SHA',digest(runtime_license)),
                 patch.object(install,'MODEL_LICENSE_SHA',digest(model_license)),
                 patch.object(install,'_opener',return_value=self.upstream)]
        for change in changes:change.start();self.addCleanup(change.stop)
        self.addCleanup(self.tmp.cleanup)

    def install_fixture(self):return self.installer.install()

    def test_plan_has_no_download_and_explains_model_quality(self):
        plan=self.installer.plan()
        self.assertTrue(plan.can_install);self.assertFalse(plan.quality_accepted);self.assertFalse(plan.vision_available)
        self.assertEqual(self.upstream.requests,[])
        with patch.object(install,'_windows_x64',return_value=False),patch.object(install,'_ram_bytes',return_value=4*1024**3):
            plan=self.installer.plan();self.assertFalse(plan.can_install);self.assertEqual(len(plan.blockers),2)

    def test_full_install_has_verified_runtime_model_licenses_and_no_python(self):
        progress=[];ready=self.installer.install(progress=progress.append)
        self.assertEqual(ready.model,'qwen3.5:4b');self.assertFalse(ready.quality_accepted)
        self.assertTrue(ready.runner.is_file());self.assertEqual(ready.weights.read_bytes(),b'fixture model weights for resume scenarios')
        self.assertFalse((self.installer.cache/'windows-runtime.zip').exists())
        self.assertFalse((self.installer.cache/self.model_blob.replace(':','-')).exists())
        self.assertFalse(self.installer.stage.exists())
        self.assertEqual(progress[-1].phase,'ready')
        self.assertEqual(install.verify_install(ready.install_dir),ready)

    def test_network_loss_resumes_large_model_with_range_and_no_runtime_redownload(self):
        url=install.REGISTRY+'blobs/'+self.model_blob;self.upstream.interrupt_url=url
        with self.assertRaisesRegex(install.ModelInstallError,'прервана'):self.installer.install()
        partial=self.installer.cache/(self.model_blob.replace(':','-')+'.partial')
        self.assertTrue(partial.is_file());self.assertGreater(partial.stat().st_size,0)
        ready=self.installer.install()
        calls=[r for r in self.upstream.requests if r.full_url==url]
        self.assertEqual(len(calls),2);self.assertTrue(calls[1].get_header('Range').startswith('bytes='))
        self.assertEqual(calls[1].get_header('If-range'),'"official-fixture"')
        self.assertEqual(sum(r.full_url==install.RUNTIME_URL for r in self.upstream.requests),1)
        self.assertTrue(ready.weights.is_file())

    def test_bad_content_range_does_not_publish_installation(self):
        self.upstream.interrupt_url=install.REGISTRY+'blobs/'+self.model_blob
        with self.assertRaises(install.ModelInstallError):self.installer.install()
        self.upstream.bad_range=True
        with self.assertRaisesRegex(install.ModelInstallError,'диапазон'):self.installer.install()
        self.assertFalse(self.installer.destination.exists())

    def test_cancel_retains_partial_without_publishing(self):
        event=threading.Event()
        def progress(update):
            if update.phase=='download' and update.item==self.model_blob.replace(':','-'):event.set()
        with self.assertRaises(install.InstallCancelled):self.installer.install(event,progress)
        self.assertFalse(self.installer.destination.exists())
        event.clear();self.assertTrue(self.installer.install(event).runner.is_file())

    def test_valid_existing_installation_is_reused_even_with_little_disk(self):
        ready=self.install_fixture();count=len(self.upstream.requests)
        with patch.object(install.shutil,'disk_usage',return_value=Mock(free=0)):
            self.assertEqual(self.installer.install(),ready)
        self.assertEqual(len(self.upstream.requests),count)

    def test_modified_runtime_is_never_silently_overwritten(self):
        ready=self.install_fixture();ready.runner.write_bytes(b'changed runtime')
        with self.assertRaises(install.ModelInstallError):self.installer.install()
        self.assertEqual(ready.runner.read_bytes(),b'changed runtime')

    def test_staging_rename_crash_recovers_without_network(self):
        ready=self.install_fixture()
        ready.install_dir.rename(self.installer.stage)
        count=len(self.upstream.requests)
        recovered=self.installer.install()
        self.assertEqual(recovered.install_dir,self.installer.destination)
        self.assertEqual(len(self.upstream.requests),count)

    def test_unrecognized_staging_directory_is_preserved(self):
        self.installer.stage.mkdir(parents=True);file=self.installer.stage/'owner-user-file.txt';file.write_text('do not touch')
        with self.assertRaises(install.ModelInstallError):self.installer.install()
        self.assertEqual(file.read_text(),'do not touch')
        self.assertEqual(self.upstream.requests,[])

    def test_parallel_installation_lock_is_not_stolen(self):
        with install._install_lock(self.installer.data_dir):
            with self.assertRaisesRegex(install.ModelInstallError,'Другая установка'):self.installer.install()
        self.assertTrue(self.installer.install().runner.is_file())

    def test_bad_hash_is_not_installed(self):
        self.bodies[install.REGISTRY+'blobs/'+self.model_blob]=b'X'*len(self.bodies[install.REGISTRY+'blobs/'+self.model_blob])
        with self.assertRaisesRegex(install.ModelInstallError,'Контрольная сумма'):self.installer.install()
        self.assertFalse(self.installer.destination.exists())

    def test_extra_file_or_symlink_cannot_pass_verification(self):
        ready=self.install_fixture();(ready.install_dir/'unexpected').write_text('extra')
        with self.assertRaises(install.ModelInstallError):install.verify_install(ready.install_dir)
        (ready.install_dir/'unexpected').unlink();ready.runner.unlink();ready.runner.symlink_to(ready.weights)
        with self.assertRaises(install.ModelInstallError):install.verify_install(ready.install_dir)

    def test_redirect_policy_does_not_allow_remote_credentials_or_plain_http(self):
        for url in ('http://registry.ollama.ai/x','https://evil.invalid/x','https://registry.ollama.ai@evil.invalid/x','https://registry.ollama.ai:444/x'):
            with self.subTest(url=url),self.assertRaises(install.ModelInstallError):install._official_url(url)
        self.assertEqual(install._official_url(install.RUNTIME_URL),install.RUNTIME_URL)

    def test_verified_owned_runtime_uses_auth_memory_and_only_loopback(self):
        ready=self.install_fixture();runtime=install.VerifiedModelRuntime(ready.install_dir,self.root/'work')
        owned=Mock();owned.poll.return_value=None
        response=Response(b'{"status":"ok"}')
        with patch.object(install.socket,'socket') as probe,patch.object(install.subprocess,'Popen',return_value=owned) as launch,patch.object(install.urllib.request,'build_opener') as opener,patch.dict(install.os.environ,{'OTHER_SERVICE_TOKEN':'private-test-value','LD_PRELOAD':'untrusted'}):
            probe.return_value.__enter__.return_value.connect_ex.return_value=1
            opener.return_value.open.return_value=response
            self.assertEqual(runtime.start(),ready)
            args=launch.call_args.args[0];environment=launch.call_args.kwargs['env']
            self.assertIn('127.0.0.1',args);self.assertNotIn(runtime.api_key,' '.join(args))
            self.assertEqual(environment['LLAMA_API_KEY'],runtime.api_key)
            self.assertNotIn('OTHER_SERVICE_TOKEN',environment);self.assertNotIn('LD_PRELOAD',environment)
            runtime.stop();owned.terminate.assert_called_once();owned.kill.assert_not_called()

    def test_runtime_never_attaches_to_an_occupied_port(self):
        ready=self.install_fixture();runtime=install.VerifiedModelRuntime(ready.install_dir,self.root/'work')
        with patch.object(install.socket,'socket') as probe,patch.object(install.subprocess,'Popen') as launch:
            probe.return_value.__enter__.return_value.connect_ex.return_value=0
            with self.assertRaisesRegex(install.ModelInstallError,'занят'):runtime.start()
            launch.assert_not_called()
