import imaplib
import tempfile
import unittest
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.mailbox import MailboxConfig, MailboxCollector, MailboxError


class Inbox:
    def __init__(self, path):
        self.runtime = Runtime(Store(path))
        self.calls = []
        self.fail = False
    def ingest(self, raw, provider, event_uid=None):
        if self.fail: raise OSError('private-secret-value')
        self.calls.append((raw, provider, event_uid))
        return {'status': 'accepted' if provider == 'drom' else 'rejected_sender'}


class Client:
    def __init__(self):
        self.calls = []; self.validity = b'123'; self.body = b'From: noreply@drom.ru\r\n\r\nHello'
        self.ids = b'1 2'; self.size = len(self.body); self.error = False
    def login(self, user, password):
        if self.error: raise imaplib.IMAP4.error('private-secret-value')
        return 'OK', []
    def select(self, folder, readonly=False):
        self.calls.append(('select', folder, readonly)); return 'OK', []
    def response(self, key): return key, [self.validity]
    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == 'search': return 'OK', [self.ids]
        if args[1] == '(UID RFC822.SIZE)':
            return 'OK', [b'1 (UID '+args[0].encode()+b' RFC822.SIZE '+str(self.size).encode()+b')']
        return 'OK', [(b'1 (UID '+args[0].encode()+b' BODY[])', self.body), b')']
    def logout(self): self.calls.append(('logout',))


class MailboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.inbox = Inbox(Path(self.temp.name)/'data.sqlite')
        self.config = MailboxConfig('imap.gmail.com', 'private@example.test', 'private-secret-value')
        self.client = Client()
    def collector(self):
        return MailboxCollector(self.inbox, self.config, client_factory=lambda config: self.client)
    def test_readonly_peek_and_persistent_uid_resume(self):
        self.assertEqual(self.collector().poll_once()['received'], 2)
        self.assertIn(('select', '"Perekup"', True), self.client.calls)
        self.assertTrue(any('(UID BODY.PEEK[])' in call for call in self.client.calls))
        self.assertEqual(self.collector().poll_once()['received'], 0)
        self.client.validity = b'456'
        self.assertEqual(self.collector().poll_once()['received'], 2)
        self.assertNotEqual(self.inbox.calls[0][2], self.inbox.calls[4][2])
    def test_failed_storage_does_not_checkpoint(self):
        self.inbox.fail = True
        with self.assertRaises(MailboxError) as raised: self.collector().poll_once()
        self.assertEqual(raised.exception.code, 'storage')
        self.assertNotIn('private-secret', str(raised.exception))
        self.inbox.fail = False
        self.assertEqual(self.collector().poll_once()['received'], 2)
    def test_oversize_never_downloaded_and_checkpointed(self):
        self.client.size = 3000000
        self.assertEqual(self.collector().poll_once()['oversize'], 2)
        self.assertFalse(any('(UID BODY.PEEK[])' in call for call in self.client.calls))
        self.assertEqual(self.collector().poll_once()['oversize'], 0)
    def test_auth_failure_redacted_and_credentials_not_in_repr(self):
        self.client.error = True
        with self.assertRaises(MailboxError) as raised: self.collector().poll_once()
        self.assertEqual(raised.exception.code, 'auth')
        self.assertNotIn('private-secret', str(raised.exception))
        self.assertNotIn('private', repr(self.config))
    def test_folder_and_host_limits(self):
        for host, folder in [('localhost', 'Perekup'), ('imap.gmail.com', 'INBOX'),
                             ('imap.gmail.com', 'Perekup\r\nSTORE 1 +FLAGS \\Seen')]:
            with self.subTest(host=host, folder=folder), self.assertRaises(ValueError):
                MailboxConfig(host, 'user', 'password', folder)
