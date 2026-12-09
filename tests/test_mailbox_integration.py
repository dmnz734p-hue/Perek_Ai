"""Synthetic IMAP transport with the real persistent Inbox and collector.

These are local integration/failure tests, not live mailbox/source acceptance.
"""
from email.message import EmailMessage
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from perekup.core import Store
from perekup.inbox import Inbox
from perekup.mailbox import DEFAULT_SENDERS, MailboxCollector, MailboxConfig, MailboxError
from perekup.runtime import Runtime

ROOT = Path(__file__).resolve().parents[1]


def synthetic_message():
    message = EmailMessage()
    message['From'] = 'noreply@drom.ru'
    message['To'] = 'synthetic-owner@example.invalid'
    message.set_content('https://auto.drom.ru/volgograd/toyota/corolla/123456789.html')
    return message.as_bytes()


class SyntheticIMAP:
    def __init__(self, messages, validity=123):
        self.messages = messages
        self.validity = validity
        self.calls = []

    def login(self, username, password): return 'OK', []
    def select(self, folder, readonly=False):
        self.calls.append(('select', folder, readonly))
        return 'OK', []
    def response(self, name): return name, [str(self.validity).encode()]
    def logout(self): self.calls.append(('logout',))
    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == 'search':
            minimum = int(args[-1].split(':')[0])
            return 'OK', [b' '.join(str(uid).encode() for uid in sorted(self.messages) if uid >= minimum)]
        uid = int(args[0]); raw = self.messages[uid]
        if args[1] == '(UID RFC822.SIZE)':
            return 'OK', [b'1 (UID '+str(uid).encode()+b' RFC822.SIZE '+str(len(raw)).encode()+b')']
        if args[1] == '(UID BODY.PEEK[])':
            return 'OK', [(b'1 (UID '+str(uid).encode()+b' BODY[] {'+str(len(raw)).encode()+b'}', raw), b')']
        raise AssertionError('Unexpected IMAP operation')


class MailboxInboxIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.store = Store(self.directory/'data.sqlite')
        self.inbox = Inbox(Runtime(self.store), DEFAULT_SENDERS)
        self.config = MailboxConfig('imap.gmail.com', 'synthetic@example.invalid', 'synthetic-app-password')
        self.client = SyntheticIMAP({1: synthetic_message()})

    def collector(self):
        return MailboxCollector(self.inbox, self.config, client_factory=lambda config: self.client)

    def count(self, table):
        with self.store.db() as c: return c.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]

    def test_real_inbox_uid_checkpoint_restart_and_repeated_body_do_not_duplicate_queue(self):
        self.assertEqual(self.collector().poll_once(), {'received': 1, 'accepted': 1, 'oversize': 0})
        self.inbox = Inbox(Runtime(Store(self.directory/'data.sqlite')), DEFAULT_SENDERS)
        self.assertEqual(self.collector().poll_once()['received'], 0)
        self.client.messages[2] = synthetic_message()
        self.assertEqual(self.collector().poll_once()['accepted'], 1)
        self.assertEqual(len(self.inbox.candidates()), 1)
        self.assertEqual(len(self.inbox.pending()), 1)
        self.assertEqual(self.count('notification_events'), 4)  # two source decisions per IMAP UID
        self.assertEqual(self.count('notification_jobs'), 1)
        self.assertEqual(self.count('listings'), 0)
        self.assertEqual(self.count('tasks'), 0)
        self.assertEqual(self.count('messages'), 0)
        self.assertIn(('select', '"Perekup"', True), self.client.calls)
        self.assertTrue(any('(UID BODY.PEEK[])' in call for call in self.client.calls))
        self.assertFalse(any(call[0].lower() in ('store', 'delete', 'expunge', 'append') for call in self.client.calls))

    def test_uidvalidity_change_is_distinct_event_but_same_candidate(self):
        self.collector().poll_once()
        self.client.validity = 456
        self.assertEqual(self.collector().poll_once()['accepted'], 1)
        self.assertEqual(self.count('notification_events'), 4)
        self.assertEqual(self.count('notification_candidates'), 1)
        self.assertEqual(self.count('notification_jobs'), 1)
        with self.store.db() as c:
            row = c.execute('SELECT uidvalidity,last_uid FROM mail_cursors').fetchone()
        self.assertEqual(tuple(row), (456, 1))

    def test_inbox_storage_failure_prevents_mail_checkpoint_and_replays_after_repair(self):
        self.collector()
        with self.store.db() as c:
            c.execute("CREATE TRIGGER reject_job BEFORE INSERT ON notification_jobs BEGIN SELECT RAISE(ABORT,'storage failure'); END")
        with self.assertRaises(MailboxError) as caught: self.collector().poll_once()
        self.assertEqual(caught.exception.code, 'storage')
        self.assertEqual(self.count('mail_cursors'), 0)
        self.assertEqual(self.count('notification_events'), 0)
        with self.store.db() as c: c.execute('DROP TRIGGER reject_job')
        self.assertEqual(self.collector().poll_once()['accepted'], 1)
        self.assertEqual(self.count('notification_jobs'), 1)
        self.assertEqual(self.count('mail_cursors'), 1)

    def test_actual_subprocess_crash_after_inbox_commit_rolls_back_partial_checkpoint(self):
        (self.directory/'synthetic.eml').write_bytes(synthetic_message())
        script = '''
from contextlib import contextmanager
import os,sys
from pathlib import Path
from perekup.core import Store
from perekup.inbox import Inbox
from perekup.mailbox import DEFAULT_SENDERS,MailboxCollector,MailboxConfig
from perekup.runtime import Runtime
class CrashStore(Store):
 @contextmanager
 def db(self):
  with super().db() as c:
   c.create_function('crash_process',0,lambda:os._exit(23))
   yield c
class Client:
 def login(self,*args): return 'OK',[]
 def select(self,*args,**kwargs): return 'OK',[]
 def response(self,name): return name,[b'123']
 def logout(self): pass
 def uid(self,command,*args):
  if command=='search': return 'OK',[b'1']
  if args[1]=='(UID RFC822.SIZE)':
   return 'OK',[b'1 (UID 1 RFC822.SIZE '+str(len(raw)).encode()+b')']
  return 'OK',[(b'1 (UID 1 BODY[] {'+str(len(raw)).encode()+b'}',raw),b')']
root=Path(sys.argv[1]);raw=(root/'synthetic.eml').read_bytes()
store=CrashStore(root/'data.sqlite');inbox=Inbox(Runtime(store),DEFAULT_SENDERS)
config=MailboxConfig('imap.gmail.com','synthetic@example.invalid','synthetic-app-password')
collector=MailboxCollector(inbox,config,client_factory=lambda cfg:Client())
with store.db() as c:
 c.execute('CREATE TRIGGER crash_checkpoint BEFORE INSERT ON mail_cursors BEGIN SELECT crash_process(); END')
collector.poll_once()
'''
        child = subprocess.run([sys.executable, '-c', script, str(self.directory)], cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(child.returncode, 23, child.stderr)
        self.assertEqual(self.count('notification_events'), 2)
        self.assertEqual(self.count('notification_jobs'), 1)
        self.assertEqual(self.count('mail_transport_events'), 0)
        self.assertEqual(self.count('mail_cursors'), 0)
        with self.store.db() as c: c.execute('DROP TRIGGER crash_checkpoint')
        self.inbox = Inbox(Runtime(Store(self.directory/'data.sqlite')), DEFAULT_SENDERS)
        self.assertEqual(self.collector().poll_once()['accepted'], 1)
        self.assertEqual(self.count('notification_events'), 2)
        self.assertEqual(self.count('notification_candidates'), 1)
        self.assertEqual(self.count('notification_jobs'), 1)
        self.assertEqual(self.count('mail_cursors'), 1)
        self.assertEqual(self.collector().poll_once()['received'], 0)
