"""Developer-only, hash-pinned offline bundle builder. Never run by the desktop app."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from perekup.model_bundle import MODEL, MODEL_DIGEST, RUNTIME_VERSION, sha256, verify_bundle, verify_text_candidate, TEXT_CANDIDATES
from perekup.runtime_pins import RUNTIME_FILE_PINS

ASSETS={
 'linux-x64':('ollama-linux-amd64.tar.zst','cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b',1678084821),
 'windows-x64':('ollama-windows-amd64.zip','fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130',1742541101),
}
REGISTRY='https://registry.ollama.ai/v2/library/qwen3.5/'
MANIFEST='models/manifests/registry.ollama.ai/library/qwen3.5/0.8b'


def fetch(url,path,digest=None,size=None):
 path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
 if path.exists():
  if (size is None or path.stat().st_size==size) and (digest is None or sha256(path)==digest): return
  raise ValueError('Existing download does not match its pinned hash')
 partial=path.with_name(path.name+'.partial')
 h=hashlib.sha256(); count=0
 try:
  with urllib.request.urlopen(url,timeout=60) as response,partial.open('xb') as output:
   while chunk:=response.read(4*1024*1024):
    count+=len(chunk)
    if count>(size if size is not None else 2*1024*1024): raise ValueError('Download exceeds pinned size')
    h.update(chunk); output.write(chunk)
  if (size is not None and count!=size) or (digest is not None and h.hexdigest()!=digest):
   raise ValueError('Downloaded size/hash does not match official pin')
  os.replace(partial,path)
 except BaseException:
  partial.unlink(missing_ok=True)
  raise


def safe_name(name):
 p=PurePosixPath(name)
 if p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name: raise ValueError('Unsafe archive path')
 return p


def unpack(archive,destination,target):
 destination.mkdir(parents=True,exist_ok=False)
 if target=='windows-x64':
  with zipfile.ZipFile(archive) as zipped:
   for entry in zipped.infolist():
    p=safe_name(entry.filename)
    if entry.is_dir(): continue
    if (entry.external_attr>>16)&0o170000==0o120000: raise ValueError('Archive symlink is not permitted')
    output=destination/str(p); output.parent.mkdir(parents=True,exist_ok=True)
    with zipped.open(entry) as source,output.open('xb') as stream: shutil.copyfileobj(source,stream)
 else:
  # Only CPU libraries and shipped license texts for the Linux smoke environment.
  # Symlinks are materialized as regular files after checking same-folder targets.
  process=subprocess.Popen(['zstd','-dc',str(archive)],stdout=subprocess.PIPE)
  links=[]
  try:
   with tarfile.open(fileobj=process.stdout,mode='r|') as tar:
    for entry in tar:
     p=safe_name(entry.name)
     chosen=str(p)=='bin/ollama' or (p.parent==PurePosixPath('lib/ollama') and entry.isfile())
     if entry.issym() and p.parent==PurePosixPath('lib/ollama'):
      target_name=safe_name(entry.linkname)
      if len(target_name.parts)!=1: raise ValueError('Unexpected runtime link target')
      links.append((p,p.parent/target_name)); continue
     if not chosen: continue
     if not entry.isfile(): raise ValueError('Unsupported runtime archive member')
     output=destination/str(p); output.parent.mkdir(parents=True,exist_ok=True)
     with tar.extractfile(entry) as source,output.open('xb') as stream: shutil.copyfileobj(source,stream)
     output.chmod(0o755 if entry.mode & 0o111 else 0o644)
   if process.wait(timeout=30)!=0: raise ValueError('Runtime decompression failed')
  finally:
   if process.stdout: process.stdout.close()
   if process.poll() is None: process.kill(); process.wait(timeout=10)
  pending=links
  while pending:
   left=[]
   for link,target_name in pending:
    if (destination/str(target_name)).is_file(): shutil.copyfile(destination/str(target_name),destination/str(link))
    else: left.append((link,target_name))
   if len(left)==len(pending): raise ValueError('Unresolved runtime archive links')
   pending=left


def prepare(output,target,archive=None):
 output=Path(output)
 if target not in RUNTIME_FILE_PINS: raise ValueError('Official runtime file authenticity pins are not available for this platform yet')
 if output.exists(): raise ValueError('Output must not exist')
 asset,digest,size=ASSETS[target]
 output.parent.mkdir(parents=True,exist_ok=True)
 # Linux CPU pack peak storage ~3.2GiB; full Windows runtime may need more.
 required=6*1024**3 if target=='windows-x64' else 4*1024**3
 if shutil.disk_usage(output.parent).free<required: raise ValueError('Insufficient free disk for verified offline bundle preparation')
 output.mkdir(parents=True)
 try:
  if archive:
   archive=Path(archive)
   if archive.stat().st_size!=size or sha256(archive)!=digest: raise ValueError('Runtime archive does not match official pin')
   unpack(archive,output/'runtime',target)
  else:
   with tempfile.TemporaryDirectory(prefix='perekup-runtime-') as tmp:
    archive=Path(tmp)/asset
    fetch(f'https://github.com/ollama/ollama/releases/download/v{RUNTIME_VERSION}/{asset}',archive,digest,size)
    unpack(archive,output/'runtime',target)
  fetch(REGISTRY+'manifests/0.8b',output/MANIFEST,MODEL_DIGEST)
  model=json.loads((output/MANIFEST).read_text())
  blobs=[model['config'],*model['layers']]
  def blob(item):
   digest=item['digest']
   if not re.fullmatch(r'sha256:[0-9a-f]{64}',digest): raise ValueError('Invalid model digest')
   fetch(REGISTRY+'blobs/'+digest,output/'models/blobs'/digest.replace(':','-'),digest[7:],item['size'])
  with ThreadPoolExecutor(max_workers=3) as pool: list(pool.map(blob,blobs))
  license_blob=next(item for item in model['layers'] if item['mediaType']=='application/vnd.ollama.image.license')
  (output/'licenses').mkdir()
  shutil.copyfile(output/'models/blobs'/license_blob['digest'].replace(':','-'),output/'licenses/model-LICENSE')
  fetch(f'https://raw.githubusercontent.com/ollama/ollama/v{RUNTIME_VERSION}/LICENSE',output/'licenses/ollama-LICENSE','5934ed2ce0d15154bcdb9c85203210abac0da4314af34081e36df4599f90b226')
  # Keep upstream notices shipped inside the selected runtime as well.
  files=[{'path':p.relative_to(output).as_posix(),'size':p.stat().st_size,'sha256':sha256(p)} for p in sorted(output.rglob('*')) if p.is_file()]
  manifest={'schema':1,'platform':target,'runtime_version':RUNTIME_VERSION,'model':MODEL,'model_digest':MODEL_DIGEST,
            'role':'fallback-smoke-only','runtime_archive_sha256':digest,'files':files,
            'sources':{'runtime':f'https://github.com/ollama/ollama/releases/tag/v{RUNTIME_VERSION}',
                       'model':'https://ollama.com/library/qwen3.5:0.8b'}}
  (output/'bundle.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
  verify_bundle(output,target)
  return manifest
 except BaseException:
  # Only remove this newly-created destination, never pre-existing user data.
  shutil.rmtree(output)
  raise


def prepare_text(output,model):
 output=Path(output)
 if output.exists(): raise ValueError('Output must not exist')
 pin=TEXT_CANDIDATES[model]
 output.parent.mkdir(parents=True,exist_ok=True)
 output.mkdir()
 try:
  fetch(REGISTRY+'manifests/'+model.split(':')[1],output/'manifest.json',pin['manifest'])
  manifest=json.loads((output/'manifest.json').read_text())
  blobs=[manifest['config'],*[item for item in manifest['layers'] if item['mediaType']!='application/vnd.ollama.image.projector']]
  if shutil.disk_usage(output).free < sum(item['size'] for item in blobs)+500*1024**2:
   raise ValueError('Insufficient disk for text candidate and 500MiB reserve')
  for item in blobs:
   digest=item['digest']
   if not re.fullmatch(r'sha256:[0-9a-f]{64}',digest): raise ValueError('Invalid model digest')
   fetch(REGISTRY+'blobs/'+digest,output/digest.replace(':','-'),digest[7:],item['size'])
  return verify_text_candidate(output,model)
 except BaseException:
  shutil.rmtree(output)
  raise


def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--platform',choices=ASSETS)
 p.add_argument('--text-candidate',choices=TEXT_CANDIDATES)
 p.add_argument('--output',type=Path,required=True)
 p.add_argument('--runtime-archive',type=Path)
 args=p.parse_args()
 if args.text_candidate:
  if args.runtime_archive or args.platform: p.error('Text candidate is separate from runtime platform/archive')
  data=prepare_text(args.output,args.text_candidate)
  print(json.dumps({'candidate':str(args.output),'model':data['model'],'vision_available':False,'quality_accepted':False,'verified':True}))
  return
 if not args.platform: p.error('--platform is required for a runtime bundle')
 data=prepare(args.output,args.platform,args.runtime_archive)
 print(json.dumps({'bundle':str(args.output),'model':data['model'],'files':len(data['files']),'platform':data['platform'],'verified':True}))

if __name__=='__main__': main()
