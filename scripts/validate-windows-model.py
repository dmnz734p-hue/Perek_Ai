"""Native Windows-only validation of explicit pinned model provisioning and inference.

Downloads public official artifacts into a new temporary directory. Publishes
JSON evidence only, never weights, runtime logs, API keys or real conversations.
The 4B model remains a candidate even if all technical checks pass.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from perekup.llm import draft_local
from perekup.model_bundle import ARCHIVE_DIGESTS, RUNTIME_VERSION, TEXT_CANDIDATES, sha256
from perekup.model_install import ModelInstaller, VerifiedModelRuntime, verify_install
from perekup.runtime_pins import RUNTIME_FILE_PINS


CASES = (
    {'name': 'ownership_documents_context', 'title': 'Kia Rio',
     'seller': 'Я собственник, документы на моё имя. Кузов без заметных дефектов.',
     'topic_terms': ('двигател', 'мотор', 'короб', 'технич', 'ремонт', 'пробег', 'осмотр')},
    {'name': 'conditional_price_context', 'title': 'Hyundai Solaris',
     'seller': 'Окончательную цену готов обсуждать только после диагностики. Машина оформлена на меня.',
     'topic_terms': ('диагност', 'проверк', 'осмотр', 'цен', 'обсужд', 'услов')},
    {'name': 'cosmetic_repair_context', 'title': 'Renault Logan',
     'seller': 'Правая передняя дверь поцарапана. Двигатель и коробка работают исправно. В такси не использовалась.',
     'topic_terms': ('двер', 'фото', 'царап', 'кузов', 'покрас', 'ремонт', 'осмотр')},
)


def _log_summary(path, secret):
    """Hash the actual owned log; never copy its contents into the evidence."""
    if not path.is_file():
        return {'present': False, 'api_key_absent': True}
    h = hashlib.sha256(); count = 0; lines = 0; tail = b''
    forbidden = secret.encode('utf-8')
    with path.open('rb') as stream:
        while block := stream.read(1024*1024):
            count += len(block)
            if count > 16*1024*1024:
                raise RuntimeError('Runtime log exceeded the evidence safety limit')
            if forbidden in tail+block:
                raise RuntimeError('Generated local API key appeared in the runtime log')
            tail = block[-max(0, len(forbidden)-1):]
            h.update(block); lines += block.count(b'\n')
    return {'present': True, 'bytes': count, 'lines': lines,
            'sha256': h.hexdigest(), 'api_key_absent': True, 'contents_uploaded': False}


def _source_revision():
    try:
        return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, check=True,
                              capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def validate(report, deadline_seconds):
    started = time.monotonic()
    report.update({'schema': 1, 'kind': 'native-windows-local-model-validation',
                   'created_at_utc': datetime.now(timezone.utc).isoformat(),
                   'platform': platform.platform(), 'python': platform.python_version(),
                   'source_revision': _source_revision(), 'model': 'qwen3.5:4b',
                   'runtime_version': RUNTIME_VERSION, 'native_inference_passed': False,
                   'quality_accepted': False, 'semantic_review_required': True,
                   'frozen_app_tested': False, 'vision_tested': False,
                   'voice_tested': False, 'live_integrations_tested': False,
                   'fixture_data_only': True, 'cases': [], 'completed': False})
    if sys.platform != 'win32' or platform.machine().lower() not in ('amd64', 'x86_64'):
        raise RuntimeError('Native Windows x64 is required; no model download attempted')
    cancel = threading.Event()
    timer = threading.Timer(deadline_seconds, cancel.set)
    timer.daemon = True
    timer.start()
    runtime = None
    try:
        with tempfile.TemporaryDirectory(prefix='perekup-native-model-') as directory:
            owned_root = Path(directory)
            # This marker is synthetic and exists only inside this newly-owned temp root.
            (owned_root/'.perekup-native-validation').write_text('SYNTHETIC_OWNED_TEMP_ONLY', encoding='ascii')
            installer = ModelInstaller(owned_root/'AppData')
            plan = installer.plan()
            report['preflight'] = {'supported_platform': plan.supported_platform,
                'physical_ram_bytes': plan.physical_ram_bytes, 'free_disk_bytes': plan.free_disk_bytes,
                'required_free_bytes': plan.required_free_bytes, 'download_bytes': plan.download_bytes,
                'can_install': plan.can_install, 'blockers': list(plan.blockers), 'warnings': list(plan.warnings)}
            if not plan.can_install:
                raise RuntimeError('Native model preflight failed: '+'; '.join(plan.blockers))
            progress_counts = {}
            last_notice = [0.0]
            def progress(update):
                progress_counts[update.phase] = progress_counts.get(update.phase, 0)+1
                current = time.monotonic()
                if current-last_notice[0] >= 15 or update.phase == 'ready':
                    # No URLs, signatures, auth headers, API keys or prompt data.
                    print(json.dumps({'phase': update.phase, 'item': update.item,
                                      'completed': update.completed, 'total': update.total},
                                     ensure_ascii=False), flush=True)
                    last_notice[0] = current
            install_start = time.monotonic()
            installed = installer.install(cancel_event=cancel, progress=progress)
            verified = verify_install(installed.install_dir)
            report['install_seconds'] = round(time.monotonic()-install_start, 3)
            report['download_and_install_completed'] = True
            report['progress_event_counts'] = progress_counts
            report['verified_artifacts'] = {
                'runtime_archive_sha256': ARCHIVE_DIGESTS['windows-x64'],
                'runtime_file_count': len(RUNTIME_FILE_PINS['windows-x64']),
                'runner_sha256': sha256(verified.runner),
                'runner_implementation_dll_sha256': sha256(verified.runtime_dir/'lib/ollama/libllama-server-impl.dll'),
                'model_manifest_sha256': TEXT_CANDIDATES[installed.model]['manifest'],
                'model_weights_sha256': sha256(verified.weights),
                'model_weights_bytes': verified.weights.stat().st_size,
                'licenses_verified': True}
            if cancel.is_set(): raise TimeoutError('Native validation deadline reached after installation')
            runtime = VerifiedModelRuntime(installed.install_dir, owned_root/'RuntimeState')
            try:
                begin = time.monotonic(); runtime.start(timeout=90)
                report['runtime_start_seconds'] = round(time.monotonic()-begin, 3)
                report['runtime_started_native_windows'] = True
                for fixture in CASES:
                    if cancel.is_set(): raise TimeoutError('Native validation deadline reached before inference')
                    begin = time.monotonic()
                    case = {'name': fixture['name'], 'seller_original': fixture['seller'],
                            'schema_question_guard_passed': False, 'quality_accepted': False,
                            'grounding_review_required': True}
                    try:
                        draft = draft_local({'title': fixture['title'], 'region': 'Волгоград',
                                             'seller_type': 'неизвестно'},
                                            [{'role': 'seller', 'body': fixture['seller'], 'status': 'recorded'}],
                                            model=runtime.model, backend=runtime.backend, api_key=runtime.api_key)
                        # Adapter already checks numeric/commitment/question/schema limits.
                        if not re.search('[А-Яа-яЁё]', draft):
                            raise ValueError('Draft did not contain Russian text')
                        case['draft'] = draft
                        case['schema_question_guard_passed'] = True
                        case['context_topic_keyword_match'] = any(term in draft.lower() for term in fixture['topic_terms'])
                        case['context_note'] = 'Keyword observation is not semantic grounding acceptance'
                    except Exception as exc:
                        case['error_type'] = type(exc).__name__
                        case['error'] = str(exc).replace(runtime.api_key, '[local-key-redacted]')[:500]
                    case['inference_seconds'] = round(time.monotonic()-begin, 3)
                    report['cases'].append(case)
                report['native_inference_passed'] = (len(report['cases']) == len(CASES) and
                    all(case['schema_question_guard_passed'] for case in report['cases']))
                report['completed'] = True
            finally:
                runtime.stop()
                report['owned_runtime_stopped'] = runtime.process is None or runtime.process.poll() is not None
                report['runtime_log'] = _log_summary(owned_root/'RuntimeState/model-runtime.log', runtime.api_key)
        report['temporary_model_data_removed'] = not owned_root.exists()
    finally:
        timer.cancel()
        report['elapsed_seconds'] = round(time.monotonic()-started, 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, default=ROOT/'release/windows-model-validation.json')
    parser.add_argument('--deadline-seconds', type=int, default=1800)
    args = parser.parse_args()
    if not 60 <= args.deadline_seconds <= 2100:
        parser.error('deadline must be between 60 and 2100 seconds')
    args.report.parent.mkdir(parents=True, exist_ok=True)
    # Claim only a new report. No pre-existing report/user file is overwritten.
    with args.report.open('x', encoding='utf-8') as output:
        report = {}
        try:
            validate(report, args.deadline_seconds)
        except Exception as exc:
            report['error_type'] = type(exc).__name__
            report['error'] = str(exc)[:500]
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.flush()
    print(json.dumps({'report': args.report.name,
                      'native_inference_passed': report.get('native_inference_passed', False),
                      'quality_accepted': False}, ensure_ascii=False), flush=True)
    return 0 if report.get('native_inference_passed') and report.get('owned_runtime_stopped') else 1


if __name__ == '__main__':
    raise SystemExit(main())
