"""Synthetic EML tests; no live mailbox or marketplace acceptance is implied."""
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from perekup.alert_mail import MAX_MESSAGE_SIZE
from perekup.core import Store
from perekup.inbox import Inbox
from perekup.runtime import Runtime

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://auto.drom.ru/volgograd/toyota/corolla/123456789.html'
OTHER_URL = 'https://auto.drom.ru/volgograd/toyota/corolla/987654321.html'


def email_bytes(url=URL, sender='notify@drom.ru'):
    message = EmailMessage()
    message['From'] = sender
    message['To'] = 'PRIVATE-OWNER@example.invalid'
    message['Subject'] = 'PRIVATE SUBJECT MUST NOT BE PERSISTED'
    message.set_content('PRIVATE BODY TOKEN-SECRET\n' + url)
    return message.as_bytes()


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.store = Store(self.path/'data.sqlite')
        self.runtime = Runtime(self.store)
        self.inbox = Inbox(self.runtime, {'drom': ['notify@drom.ru']})

    def tearDown(self): self.tmp.cleanup()

    def count(self, table):
        with self.store.db() as c: return c.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]

    def test_exact_sender_and_reference_create_only_unverified_candidate_queue(self):
        raw = email_bytes(URL+'?utm_source=private#tracking')
        result = self.inbox.ingest(raw, 'drom', 'private-mailbox-uidvalidity-1-uid-7')
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['authentication'], 'not_verified')
        candidate = self.inbox.candidates()[0]
        self.assertEqual(candidate['url'], URL)
        self.assertEqual(candidate['status'], 'unverified')
        self.assertEqual(self.inbox.pending()[0]['kind'], 'verify_listing')
        self.assertEqual(self.store.all(), [])
        self.assertEqual(self.count('tasks'), 0)
        self.assertEqual(self.count('messages'), 0)
        with self.store.db() as c:
            serialized = str(list(c.iterdump()))
        for private in ('PRIVATE SUBJECT', 'PRIVATE BODY', 'TOKEN-SECRET', 'PRIVATE-OWNER', 'private-mailbox'):
            self.assertNotIn(private, serialized)

    def test_repeat_uid_duplicate_copies_restart_and_parallel_ingest_are_idempotent(self):
        raw = email_bytes()
        self.inbox.ingest(raw, 'drom', 'mailbox:1:7')
        restarted = Inbox(Runtime(self.store), {'drom': ['notify@drom.ru']})
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: restarted.ingest(raw, 'drom', 'mailbox:1:7'), range(4)))
        self.assertTrue(all(result['duplicate'] for result in results))
        self.assertEqual(self.count('notification_events'), 1)
        self.assertEqual(self.count('notification_candidates'), 1)
        self.assertEqual(self.count('notification_jobs'), 1)
        other_event = restarted.ingest(raw, 'drom', 'mailbox:1:8')
        self.assertFalse(other_event['duplicate'])
        self.assertEqual(self.count('notification_events'), 2)
        self.assertEqual(self.count('notification_candidates'), 1)
        self.assertEqual(self.count('notification_jobs'), 1)

    def test_conflicting_uid_is_durable_and_does_not_import_replacement(self):
        first = self.inbox.ingest(email_bytes(), 'drom', 'mailbox:1:7')
        conflict = self.inbox.ingest(email_bytes(OTHER_URL), 'drom', 'mailbox:1:7')
        self.assertEqual(first['event_key'], conflict['event_key'])
        self.assertEqual(conflict['status'], 'event_conflict')
        self.assertEqual(self.inbox.candidates()[0]['url'], URL)
        self.assertEqual(self.count('notification_conflicts'), 1)
        self.inbox.ingest(email_bytes(OTHER_URL), 'drom', 'mailbox:1:7')
        self.assertEqual(self.count('notification_conflicts'), 1)

    def test_sender_rejection_does_not_trust_displayname_multiple_from_or_fake_domain(self):
        for sender in ('notify@drom.ru.evil.invalid', 'notify@sub.drom.ru',
                       '"notify@drom.ru" <attacker@example.invalid>',
                       'notify@drom.ru, attacker@example.invalid'):
            with self.subTest(sender=sender):
                result = self.inbox.ingest(email_bytes(sender=sender), 'drom')
                self.assertEqual(result['status'], 'rejected_sender')
        raw = email_bytes().replace(b'From: notify@drom.ru', b'From: notify@drom.ru\nFrom: attacker@example.invalid')
        self.assertEqual(self.inbox.ingest(raw, 'drom')['status'], 'rejected_sender')
        self.assertEqual(self.count('notification_candidates'), 0)

    def test_explicit_domain_allowlist_is_exact_and_still_not_authentication(self):
        inbox = Inbox(self.runtime, {'drom': ['@drom.ru']})
        self.assertEqual(inbox.ingest(email_bytes(sender='other@drom.ru'), 'drom')['status'], 'accepted')
        self.assertEqual(inbox.ingest(email_bytes(sender='other@sub.drom.ru'), 'drom')['status'], 'rejected_sender')
        self.assertEqual(inbox.candidates()[0]['authentication'], 'not_verified')

    def test_empty_oversize_and_parser_failures_are_durable_without_raw_exception(self):
        self.assertEqual(self.inbox.ingest(email_bytes(url='no listing'), 'drom')['status'], 'no_references')
        self.assertEqual(self.inbox.ingest(b'x'*(MAX_MESSAGE_SIZE+1), 'drom')['status'], 'oversize')
        with patch('perekup.inbox.listing_alerts', side_effect=ValueError('PRIVATE PARSER SECRET')):
            result = self.inbox.ingest(email_bytes(), 'drom')
        self.assertEqual(result['status'], 'parse_error')
        self.assertNotIn('PRIVATE', str(result))
        self.assertEqual(self.inbox.ingest(email_bytes(), 'drom')['status'], 'parse_error')
        self.assertEqual(self.count('notification_candidates'), 0)

    def test_candidate_reference_and_durable_event_rollback_together_on_storage_failure(self):
        with self.store.db() as c:
            c.execute("CREATE TRIGGER reject_notification_job BEFORE INSERT ON notification_jobs BEGIN SELECT RAISE(ABORT,'disk-like failure'); END")
        with self.assertRaises(sqlite3.IntegrityError): self.inbox.ingest(email_bytes(), 'drom', 'uid-7')
        self.assertEqual(self.count('notification_events'), 0)
        self.assertEqual(self.count('notification_candidates'), 0)
        with self.store.db() as c: c.execute('DROP TRIGGER reject_notification_job')
        self.assertEqual(self.inbox.ingest(email_bytes(), 'drom', 'uid-7')['status'], 'accepted')

    def test_poll_rotates_durably_and_reads_late_files_without_highwater_loss(self):
        folder = self.path/'eml'
        folder.mkdir()
        for index in range(3): (folder/f'{index}.eml').write_bytes(email_bytes(URL.replace('123456789', str(10000000+index))))
        inbox = Inbox(self.runtime, {'drom': ['notify@drom.ru']}, max_files=1)
        for _ in range(3):
            inbox.poll_once(folder, 'drom')
            inbox = Inbox(Runtime(self.store), {'drom': ['notify@drom.ru']}, max_files=1)
        self.assertEqual(len(inbox.candidates()), 3)
        late = folder/'late.eml'
        late.write_bytes(email_bytes(OTHER_URL)); os.utime(late, (1, 1))
        for _ in range(4): inbox.poll_once(folder, 'drom')
        self.assertEqual(len(inbox.candidates()), 4)
        self.assertEqual(len(list(folder.glob('*.eml'))), 4)

    def test_file_edits_with_same_size_and_mtime_are_detected_on_next_rotation(self):
        folder = self.path/'eml'; folder.mkdir()
        file = folder/'one.eml'; file.write_bytes(email_bytes())
        self.inbox.poll_once(folder, 'drom')
        before = file.stat(); file.write_bytes(email_bytes(OTHER_URL))
        self.assertEqual(file.stat().st_size, before.st_size)
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.inbox.poll_once(folder, 'drom')
        self.assertEqual(self.count('notification_candidates'), 2)

    def test_unstable_file_failure_is_durable_and_does_not_block_other_files(self):
        folder = self.path/'eml'; folder.mkdir()
        (folder/'one.eml').write_bytes(email_bytes())
        (folder/'two.eml').write_bytes(email_bytes(OTHER_URL))
        original = self.inbox._read_stable
        def fail_one(path):
            if path.name == 'one.eml': raise ValueError('file_changed')
            return original(path)
        with patch.object(self.inbox, '_read_stable', side_effect=fail_one):
            result = self.inbox.poll_once(folder, 'drom')
        self.assertEqual(result['processed'], 2)
        self.assertEqual(self.count('notification_file_failures'), 1)
        self.assertEqual(self.count('notification_candidates'), 1)
        self.inbox.poll_once(folder, 'drom')
        self.assertEqual(self.count('notification_file_failures'), 0)
        self.assertEqual(self.count('notification_candidates'), 2)

    def test_failed_storage_does_not_advance_file_cursor(self):
        folder = self.path/'eml'; folder.mkdir(); (folder/'one.eml').write_bytes(email_bytes())
        with self.store.db() as c:
            c.execute("CREATE TRIGGER reject_notification_cursor BEFORE INSERT ON notification_cursors BEGIN SELECT RAISE(ABORT,'failure'); END")
        with self.assertRaises(sqlite3.IntegrityError): self.inbox.poll_once(folder, 'drom')
        self.assertEqual(self.count('notification_candidates'), 0)
        self.assertEqual(self.count('notification_events'), 0)
        self.assertEqual(self.count('notification_cursors'), 0)
        with self.store.db() as c: c.execute('DROP TRIGGER reject_notification_cursor')
        self.assertEqual(len(self.inbox.poll_once(folder, 'drom')['candidate_ids']), 1)

    def test_subdirectories_attachments_and_symlinks_are_not_scanned(self):
        folder = self.path/'eml'; folder.mkdir()
        nested = folder/'nested'; nested.mkdir(); (nested/'hidden.eml').write_bytes(email_bytes())
        (folder/'ignored.txt').write_bytes(email_bytes())
        target = self.path/'outside.eml'; target.write_bytes(email_bytes())
        try: (folder/'linked.eml').symlink_to(target)
        except (OSError, NotImplementedError): pass
        self.assertEqual(self.inbox.poll_once(folder, 'drom')['processed'], 0)
        self.assertEqual(self.count('notification_events'), 0)

    def test_changed_url_for_same_id_requires_review_and_one_job(self):
        self.inbox.ingest(email_bytes(), 'drom', 'first')
        self.inbox.ingest(email_bytes(URL.replace('/toyota/', '/honda/')), 'drom', 'second')
        self.assertEqual(self.inbox.candidates()[0]['status'], 'needs_review')
        self.assertEqual(self.count('notification_candidates'), 1)
        self.assertEqual(self.count('notification_jobs'), 1)
        self.assertEqual(self.count('notification_conflicts'), 1)

    def test_real_subprocess_crash_in_open_transaction_rolls_back_event_and_cursor(self):
        folder = self.path/'eml'; folder.mkdir(); (folder/'one.eml').write_bytes(email_bytes())
        script = '''
import os,sys
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.inbox import Inbox
root=Path(sys.argv[1]); store=Store(root/'data.sqlite')
class CrashInbox(Inbox):
 @staticmethod
 def _advance(c,directory_key,file_key):
  Inbox._advance(c,directory_key,file_key)
  os._exit(19)
CrashInbox(Runtime(store),{'drom':['notify@drom.ru']}).poll_once(root/'eml','drom')
'''
        child = subprocess.run([sys.executable, '-c', script, str(self.path)], cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(child.returncode, 19, child.stderr)
        self.assertEqual(self.count('notification_events'), 0)
        self.assertEqual(self.count('notification_candidates'), 0)
        self.assertEqual(self.count('notification_cursors'), 0)
        result = self.inbox.poll_once(folder, 'drom')
        self.assertEqual(len(result['candidate_ids']), 1)
        self.assertEqual(self.count('notification_jobs'), 1)

    def test_explicit_reprocess_preserves_original_failure_and_is_revision_idempotent(self):
        raw = email_bytes()
        with patch('perekup.inbox.listing_alerts', side_effect=ValueError('bad parser')):
            original = self.inbox.ingest(raw, 'drom', 'uid-7')
        retried = self.inbox.reprocess(raw, 'drom', 'uid-7', revision='parser-2')
        self.assertEqual(original['status'], 'parse_error')
        self.assertEqual(retried['status'], 'accepted')
        self.assertNotEqual(original['event_key'], retried['event_key'])
        self.assertEqual(retried['original_event_key'], original['event_key'])
        self.assertTrue(self.inbox.reprocess(raw, 'drom', 'uid-7', revision='parser-2')['duplicate'])
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT status FROM notification_events WHERE event_key=?', (original['event_key'],)).fetchone()[0], 'parse_error')
        self.assertEqual(self.count('notification_events'), 2)
        self.assertEqual(self.count('notification_reprocess'), 1)
        self.assertEqual(self.count('notification_candidates'), 1)
        self.assertEqual(self.count('notification_jobs'), 1)

    def test_reprocess_revalidates_sender_after_explicit_config_change(self):
        raw = email_bytes(sender='new@drom.ru')
        self.assertEqual(self.inbox.ingest(raw, 'drom')['status'], 'rejected_sender')
        self.assertEqual(self.inbox.reprocess(raw, 'drom', revision='still-not-allowed')['status'], 'rejected_sender')
        configured = Inbox(self.runtime, {'drom': ['new@drom.ru']})
        result = configured.reprocess(raw, 'drom', revision='allowlist-2')
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['authentication'], 'not_verified')
        self.assertEqual(self.count('notification_events'), 3)

    def test_reprocess_rejects_changed_bytes_accepted_events_and_conflicts(self):
        raw = email_bytes()
        self.inbox.ingest(raw, 'drom', 'accepted-uid')
        with self.assertRaises(ValueError):
            self.inbox.reprocess(raw, 'drom', 'accepted-uid', revision='parser-2')
        with patch('perekup.inbox.listing_alerts', return_value=[]):
            self.inbox.ingest(raw, 'drom', 'failed-uid')
        with self.assertRaises(ValueError):
            self.inbox.reprocess(email_bytes(OTHER_URL), 'drom', 'failed-uid', revision='parser-2')
        self.inbox.ingest(email_bytes(OTHER_URL), 'drom', 'failed-uid')
        with self.assertRaises(ValueError):
            self.inbox.reprocess(raw, 'drom', 'failed-uid', revision='parser-2')
        self.assertEqual(self.count('notification_reprocess'), 0)

    def test_reprocess_failure_link_and_retry_candidate_are_atomic(self):
        raw = email_bytes()
        with patch('perekup.inbox.listing_alerts', return_value=[]):
            self.inbox.ingest(raw, 'drom', 'failed-uid')
        with self.store.db() as c:
            c.execute("CREATE TRIGGER reject_retry BEFORE INSERT ON notification_reprocess BEGIN SELECT RAISE(ABORT,'disk-like failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.inbox.reprocess(raw, 'drom', 'failed-uid', revision='parser-2')
        self.assertEqual(self.count('notification_events'), 1)
        self.assertEqual(self.count('notification_candidates'), 0)
        self.assertEqual(self.count('notification_jobs'), 0)
