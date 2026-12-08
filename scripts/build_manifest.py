"""Record actual build inputs and artifacts; never attest product acceptance."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DEPENDENCIES = ('pyinstaller', 'pyinstaller-hooks-contrib', 'altgraph', 'packaging',
                'setuptools', 'pefile', 'pywin32-ctypes')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def file_record(path):
    return {'path': path.relative_to(ROOT).as_posix(), 'bytes': path.stat().st_size,
            'sha256': digest(path)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--iscc', type=Path)
    parser.add_argument('--checksums', action='store_true')
    parser.add_argument('--stage-model-bundle', type=Path)
    args = parser.parse_args()
    if args.stage_model_bundle:
        sys.path.insert(0, str(ROOT))
        from perekup.model_bundle import verify_bundle
        bundle = verify_bundle(args.stage_model_bundle, 'windows-x64')
        destination = ROOT / 'dist' / 'PerekupAI' / 'model-bundle'
        destination.mkdir(exist_ok=False)
        for name in ['bundle.json', *(item['path'] for item in bundle['files'])]:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args.stage_model_bundle / name, target)
        verify_bundle(destination, 'windows-x64')
        return
    release = ROOT / 'release'
    release.mkdir(exist_ok=True)
    if args.checksums:
        artifacts = sorted(p for p in release.rglob('*') if p.is_file() and p != release / 'SHA256SUMS.txt')
        if not any(p.suffix == '.exe' for p in artifacts):
            raise SystemExit('Installer is missing; checksums cannot mark a successful build')
        (release / 'SHA256SUMS.txt').write_text(
            ''.join(f'{digest(p)}  {p.relative_to(release).as_posix()}\n' for p in artifacts), encoding='utf-8')
        return
    if sys.platform != 'win32' or not args.iscc or not args.iscc.is_file():
        raise SystemExit('A native Windows host and actual Inno Setup compiler are required')
    for name, version in re.findall(r'^([\w-]+)==([^\s]+)', (ROOT / 'scripts' / 'requirements-build.lock').read_text(), re.M):
        if importlib.metadata.version(name) != version:
            raise SystemExit(f'Build dependency version differs from lock: {name}')
    source = sorted(p for directory in ('perekup', 'scripts', 'installer', '.github', 'tests', 'docs')
                    for p in (ROOT / directory).rglob('*')
                    if p.is_file() and '__pycache__' not in p.parts)
    source.extend(ROOT / name for name in ('run.py', 'README.md', 'AGENTS.md'))
    dependencies = []
    notices = ['PEREKUP AI PRO — engineering build dependency notices',
               'This inventory is not a completed redistribution audit. Models are not bundled.\n']
    for name in DEPENDENCIES:
        distribution = importlib.metadata.distribution(name)
        metadata = distribution.metadata
        licenses = []
        for entry in distribution.files or ():
            if any(word in entry.name.lower() for word in ('license', 'copying')):
                path = Path(distribution.locate_file(entry))
                if path.is_file():
                    licenses.append({'file': str(entry), 'sha256': digest(path)})
                    notices.append(f'\n--- {name} {distribution.version}: {entry} ---\n'
                                   + path.read_text(encoding='utf-8', errors='replace'))
        dependencies.append({'name': name, 'version': distribution.version,
                             'license': metadata.get('License-Expression') or metadata.get('License'),
                             'license_files': licenses})
    # Python's distribution notice covers Python; Tcl/Tk notices must additionally be
    # inspected in the exact frozen distribution before a distributable product release.
    python_notice = Path(sys.base_prefix) / 'LICENSE.txt'
    if python_notice.is_file():
        notices.append('\n--- CPython LICENSE.txt ---\n' + python_notice.read_text(encoding='utf-8'))
    else:
        raise SystemExit('CPython redistribution notice is missing')
    (release / 'THIRD-PARTY-NOTICES.txt').write_text('\n'.join(notices), encoding='utf-8')
    revision = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True,
                              capture_output=True, check=True).stdout.strip()
    dirty = subprocess.run(['git', 'status', '--porcelain'], cwd=ROOT, text=True,
                           capture_output=True, check=True).stdout.strip() != ''
    model_manifest = ROOT / 'dist' / 'PerekupAI' / 'model-bundle' / 'bundle.json'
    model_bundle = {'included': False}
    if model_manifest.is_file():
        bundle_data = json.loads(model_manifest.read_text(encoding='utf-8'))
        model_bundle = {'included': True, 'model': bundle_data['model'],
                        'model_digest': bundle_data['model_digest'],
                        'runtime_version': bundle_data['runtime_version'],
                        'platform': bundle_data['platform'], 'inference_tested': False}
    manifest = {
        'kind': 'engineering-build', 'product_accepted': False,
        'created_at': datetime.now(timezone.utc).isoformat(),
        'platform': platform.platform(), 'python': platform.python_version(),
        'revision': revision, 'working_tree_dirty': dirty,
        'compiler_sha256': digest(args.iscc),
        'offline_model_bundle': model_bundle,
        'build_dependencies': dependencies,
        'source_files': [file_record(path) for path in sorted(source)],
        'frozen_files': [file_record(path) for path in sorted((ROOT / 'dist' / 'PerekupAI').rglob('*'))
                         if path.is_file()],
        'release_blockers': ['Windows 10/11 clean installation acceptance',
                             'offline models and runtime packaging plus license audit',
                             'authorized live integrations and VK acceptance',
                             'Russian network and target hardware validation',
                             'actual 168-hour stability test'],
    }
    (release / 'build-manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
