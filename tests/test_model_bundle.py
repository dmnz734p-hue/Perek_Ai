"""Synthetic tiny bundle tests; never claim these are actual weight inference."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,Mock
import zipfile
from perekup import model_bundle as bundle


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/'pack';self.root.mkdir()
        self.target='windows-x64' if os.name=='nt' else 'linux-x64'
        self.executable='runtime/ollama.exe' if os.name=='nt' else 'runtime/bin/ollama'
        config=b'{}';weights=b'not real model: integrity fixture'
        h=lambda b:hashlib.sha256(b).hexdigest()
        self.digest=h(weights)
        model={'config':{'digest':'sha256:'+h(config),'size':len(config)},'layers':[{'digest':'sha256:'+h(weights),'size':len(weights)}]}
        raw=json.dumps(model).encode();self.manifest_digest=h(raw)
        files={self.executable:b'not executable fixture','licenses/ollama-LICENSE':b'MIT fixture',
               'licenses/model-LICENSE':b'license fixture','models/manifests/registry.ollama.ai/library/qwen3.5/0.8b':raw,
               'models/blobs/sha256-'+h(config):config,'models/blobs/sha256-'+h(weights):weights}
        for name,body in files.items():
            p=self.root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(body)
        (self.root/self.executable).chmod(0o755)
        self.manifest={'schema':1,'platform':self.target,'runtime_version':bundle.RUNTIME_VERSION,
                       'runtime_archive_sha256':bundle.ARCHIVE_DIGESTS[self.target],'model':bundle.MODEL,
                       'model_digest':self.manifest_digest,'files':[{'path':name,'size':len(body),'sha256':h(body)} for name,body in files.items()]}
        self.write_manifest()
        self.pin=patch.object(bundle,'MODEL_DIGEST',self.manifest_digest);self.pin.start()
        self.runtime_pin=patch.object(bundle,'RUNTIME_FILE_PINS',{self.target:{self.executable:h(files[self.executable])}});self.runtime_pin.start()

    def tearDown(self):self.runtime_pin.stop();self.pin.stop();self.tmp.cleanup()
    def write_manifest(self): (self.root/'bundle.json').write_text(json.dumps(self.manifest))

    def test_complete_registered_bundle(self):
        self.assertEqual(bundle.verify_bundle(self.root)['model'],bundle.MODEL)

    def test_tampered_file_and_unregistered_library_are_rejected(self):
        (self.root/'runtime/injected.so').write_bytes(b'extra')
        with self.assertRaisesRegex(ValueError,'незарегистрированные'):bundle.verify_bundle(self.root)
        (self.root/'runtime/injected.so').unlink()
        (self.root/'licenses/model-LICENSE').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'контрольная сумма'):bundle.verify_bundle(self.root)

    def test_path_traversal_and_absolute_are_rejected(self):
        for path in ('../outside','/etc/passwd','runtime\\bad'):
            self.manifest['files'][0]['path']=path;self.write_manifest()
            with self.subTest(path=path),self.assertRaises(ValueError):bundle.verify_bundle(self.root)

    def test_symlink_is_rejected(self):
        original=self.root/'licenses/model-LICENSE';original.unlink()
        try: original.symlink_to(self.root/'licenses/ollama-LICENSE')
        except OSError as exc:
            if os.name=='nt' and getattr(exc,'winerror',None)==1314: self.skipTest('Windows account lacks symlink privilege')
            raise
        with self.assertRaisesRegex(ValueError,'Символическая'):bundle.verify_bundle(self.root)

    def test_unknown_source_or_platform_is_rejected(self):
        for name,value in [('runtime_archive_sha256','fake'),('platform','linux-x64' if self.target=='windows-x64' else 'windows-x64')]:
            previous=self.manifest[name];self.manifest[name]=value;self.write_manifest()
            with self.subTest(name=name),self.assertRaises(ValueError):bundle.verify_bundle(self.root)
            self.manifest[name]=previous

    def test_missing_blob_is_rejected(self):
        (self.root/('models/blobs/sha256-'+self.digest)).unlink()
        with self.assertRaises(ValueError):bundle.verify_bundle(self.root)

    def test_only_owned_process_is_stopped(self):
        runtime=bundle.BundledRuntime(self.root,Path(self.tmp.name)/'state')
        owned=Mock();owned.poll.return_value=None;runtime.process=owned
        runtime.stop()
        owned.terminate.assert_called_once();owned.wait.assert_called_once_with(timeout=10)
        owned.kill.assert_not_called()
        with self.assertRaises(ValueError):bundle.BundledRuntime(self.root,self.root,backend='remote')

    def test_invalid_bundle_cannot_launch_process(self):
        (self.root/'licenses/model-LICENSE').unlink()
        with patch.object(bundle.subprocess,'Popen') as launch:
            with self.assertRaises(ValueError):bundle.BundledRuntime(self.root,self.root).start()
            launch.assert_not_called()

    def test_archive_zip_path_traversal_cannot_escape(self):
        script=Path(__file__).resolve().parents[1]/'scripts/prepare-model-bundle.py'
        spec=importlib.util.spec_from_file_location('prepare_model_fixture',script)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        archive=Path(self.tmp.name)/'bad.zip'
        with zipfile.ZipFile(archive,'w') as z:z.writestr('../outside',b'bad')
        with self.assertRaisesRegex(ValueError,'Unsafe archive path'):
            module.unpack(archive,Path(self.tmp.name)/'unpack','windows-x64')
        self.assertFalse((Path(self.tmp.name)/'outside').exists())

    def test_owned_runner_has_loopback_cloud_disabled_and_ephemeral_auth(self):
        runner=self.root/('runtime/lib/ollama/llama-server.exe' if os.name=='nt' else 'runtime/lib/ollama/llama-server');runner.parent.mkdir(parents=True);runner.write_bytes(b'fixture')
        runtime=bundle.BundledRuntime(self.root,Path(self.tmp.name)/'state',backend='llama_cpp')
        process=Mock();process.poll.return_value=None
        response=Mock();response.read.return_value=b'{"status":"ok"}'
        with patch.dict(os.environ,{'UNRELATED_SERVICE_TOKEN':'test-secret-not-forwarded','LD_PRELOAD':'test-untrusted-loader'}),patch.object(bundle,'verify_bundle',return_value={'runtime_version':bundle.RUNTIME_VERSION}),patch.object(bundle.socket,'socket') as probe,patch.object(bundle.subprocess,'Popen',return_value=process) as launch,patch.object(bundle.urllib.request,'build_opener') as opener:
            probe.return_value.__enter__.return_value.connect_ex.return_value=1
            opener.return_value.open.return_value.__enter__.return_value=response
            runtime.start()
            args=launch.call_args.args[0];environment=launch.call_args.kwargs['env']
            self.assertIn('127.0.0.1',args)
            self.assertEqual(environment['OLLAMA_NO_CLOUD'],'1')
            self.assertNotIn('UNRELATED_SERVICE_TOKEN',environment)
            self.assertNotIn('LD_PRELOAD',environment)
            self.assertEqual(environment['LLAMA_API_KEY'],runtime.api_key)
            self.assertNotIn(runtime.api_key,' '.join(args))
            self.assertEqual(environment.get('HOME'),os.environ.get('HOME'))
            runtime.stop()

    def test_self_consistent_forged_manifest_cannot_replace_runtime(self):
        content=b'substituted runtime executable'
        path=self.root/self.executable;path.write_bytes(content)
        item=next(x for x in self.manifest['files'] if x['path']==self.executable)
        item['size']=len(content);item['sha256']=hashlib.sha256(content).hexdigest();self.write_manifest()
        with self.assertRaisesRegex(ValueError,'закреплённым официальным'):
            bundle.verify_bundle(self.root)

    def test_platform_without_runtime_file_pins_fails_closed(self):
        with patch.object(bundle,'RUNTIME_FILE_PINS',{}),self.assertRaisesRegex(ValueError,'не подтверждены'):
            bundle.verify_bundle(self.root)

    def test_text_candidate_integrity_is_separate_and_never_vision(self):
        root=Path(self.tmp.name)/'text';root.mkdir()
        config=b'{}';weights=b'synthetic candidate weights'
        digest=lambda raw:hashlib.sha256(raw).hexdigest()
        manifest={'config':{'digest':'sha256:'+digest(config),'size':len(config)},'layers':[{'mediaType':'application/vnd.ollama.image.model','digest':'sha256:'+digest(weights),'size':len(weights)}]}
        raw=json.dumps(manifest).encode();(root/'manifest.json').write_bytes(raw)
        (root/('sha256-'+digest(config))).write_bytes(config)
        (root/('sha256-'+digest(weights))).write_bytes(weights)
        known={'qwen3.5:4b':{'manifest':digest(raw),'model':digest(weights),'size':len(weights)}}
        with patch.object(bundle,'TEXT_CANDIDATES',known):
            info=bundle.verify_text_candidate(root)
            self.assertFalse(info['vision_available']);self.assertFalse(info['quality_accepted'])
            (root/'unexpected').write_bytes(b'extra')
            with self.assertRaises(ValueError):bundle.verify_text_candidate(root)

    def test_text_candidate_requires_pinned_model_and_appropriate_backend(self):
        with self.assertRaises(ValueError):bundle.verify_text_candidate(self.root,'qwen3.5:9b')
        with self.assertRaises(ValueError):bundle.BundledRuntime(self.root,self.root,backend='ollama',candidate_dir=self.root)
