"""Read-only dedicated IMAP folder intake. No mailbox flags or messages changed."""
from dataclasses import dataclass, field
import hashlib
import imaplib
import re
import ssl

from .alert_mail import MAX_MESSAGE_SIZE

HOSTS = ('imap.gmail.com', 'imap.yandex.ru', 'imap.mail.ru', 'imap.rambler.ru')
DEFAULT_SENDERS = {'drom': ('@drom.ru',), 'auto.ru': ('@auto.ru',)}


class MailboxError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__({'auth': 'Почта: проверьте доступ IMAP и пароль приложения.',
                          'folder': 'Почта: выделенная папка не найдена или недоступна.',
                          'network': 'Почта: ошибка сети или ответа сервера.',
                          'storage': 'Почта: запись не сохранена; получение остановлено.'}[code])


@dataclass(frozen=True)
class MailboxConfig:
    host: str
    username: str = field(repr=False)
    password: str = field(repr=False)
    folder: str = 'Perekup'

    def __post_init__(self):
        if self.host not in HOSTS:
            raise ValueError('Выберите официальный IMAP-сервер из списка')
        if any(not isinstance(x, str) or not x or len(x) > 1024 or
               any(ord(c) < 32 or ord(c) == 127 for c in x)
               for x in (self.username, self.password, self.folder)):
            raise ValueError('Некорректные настройки почты')
        if (not self.folder.isascii() or self.folder.casefold() in
                ('inbox', '[gmail]/all mail', '[google mail]/all mail')):
            raise ValueError('Нужна отдельная папка с латинским именем, например Perekup')

    @property
    def namespace(self):
        return hashlib.sha256((self.host+'\0'+self.username+'\0'+self.folder).encode()).hexdigest()


class MailboxCollector:
    def __init__(self, inbox, config, *, client_factory=None, batch_size=25):
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError('Некорректный размер пакета почты')
        self.inbox, self.config, self.batch_size = inbox, config, batch_size
        self.client_factory = client_factory or self._connect
        with inbox.runtime.store.db() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS mail_cursors(
                namespace TEXT PRIMARY KEY, uidvalidity INTEGER NOT NULL, last_uid INTEGER NOT NULL)''')
            c.execute('''CREATE TABLE IF NOT EXISTS mail_transport_events(
                event_key TEXT PRIMARY KEY, outcome TEXT NOT NULL)''')

    @staticmethod
    def _connect(config):
        return imaplib.IMAP4_SSL(config.host, 993, ssl_context=ssl.create_default_context(), timeout=20)

    @staticmethod
    def _ok(status):
        if status != 'OK':
            raise MailboxError('network')

    def _checkpoint(self, validity, uid, event, outcome):
        # Inbox.ingest commits before this cursor. A crash in between only causes
        # safe replay through its event/candidate UNIQUE constraints.
        try:
            with self.inbox.runtime.store.db() as c:
                c.execute('INSERT OR IGNORE INTO mail_transport_events VALUES(?,?)', (event, outcome))
                c.execute('INSERT INTO mail_cursors VALUES(?,?,?) ON CONFLICT(namespace) DO UPDATE SET '
                          'uidvalidity=excluded.uidvalidity,last_uid=excluded.last_uid',
                          (self.config.namespace, validity, uid))
        except Exception:
            raise MailboxError('storage') from None

    def poll_once(self, stop=None):
        client = None
        result = {'received': 0, 'accepted': 0, 'oversize': 0}
        try:
            client = self.client_factory(self.config)
            try:
                self._ok(client.login(self.config.username, self.config.password)[0])
            except imaplib.IMAP4.error:
                raise MailboxError('auth') from None
            quoted = '"' + self.config.folder.replace('\\', '\\\\').replace('"', '\\"') + '"'
            if client.select(quoted, readonly=True)[0] != 'OK':
                raise MailboxError('folder')
            kind, values = client.response('UIDVALIDITY')
            if kind != 'UIDVALIDITY' or len(values or []) != 1 or not re.fullmatch(rb'[1-9][0-9]{0,9}', values[0] or b''):
                raise MailboxError('network')
            validity = int(values[0])
            if validity > 4294967295:
                raise MailboxError('network')
            with self.inbox.runtime.store.db() as c:
                old = c.execute('SELECT uidvalidity,last_uid FROM mail_cursors WHERE namespace=?',
                                (self.config.namespace,)).fetchone()
            last = old['last_uid'] if old and old['uidvalidity'] == validity else 0
            status, found = client.uid('search', None, 'UID', f'{last+1}:*')
            self._ok(status)
            if len(found or []) != 1 or not isinstance(found[0], bytes) or len(found[0]) > 2*1024*1024:
                raise MailboxError('network')
            ids = found[0].split()
            if any(not re.fullmatch(rb'[1-9][0-9]{0,9}', item) for item in ids):
                raise MailboxError('network')
            if any(int(item) > 4294967295 for item in ids):
                raise MailboxError('network')
            for uid in sorted({int(item) for item in ids if int(item) > last})[:self.batch_size]:
                if stop is not None and stop.is_set():
                    break
                event = self.config.namespace + ':' + str(validity) + ':' + str(uid)
                status, parts = client.uid('fetch', str(uid), '(UID RFC822.SIZE)')
                self._ok(status)
                metadata = b' '.join(p for p in (parts or []) if isinstance(p, bytes))
                sizes = re.findall(rb'RFC822.SIZE ([0-9]+)', metadata)
                returned = re.findall(rb'UID ([0-9]+)', metadata)
                if len(sizes) != 1 or returned != [str(uid).encode()]:
                    raise MailboxError('network')
                if int(sizes[0]) > MAX_MESSAGE_SIZE:
                    self._checkpoint(validity, uid, event, 'oversize')
                    result['oversize'] += 1
                    continue
                status, parts = client.uid('fetch', str(uid), '(UID BODY.PEEK[])')
                self._ok(status)
                bodies = [p[1] for p in (parts or []) if isinstance(p, tuple) and len(p) == 2]
                headers = [p[0] for p in (parts or []) if isinstance(p, tuple) and len(p) == 2]
                if len(bodies) != 1 or not isinstance(bodies[0], bytes) or len(bodies[0]) > MAX_MESSAGE_SIZE:
                    raise MailboxError('network')
                if not isinstance(headers[0], bytes) or re.findall(rb'UID ([0-9]+)', headers[0]) != [str(uid).encode()]:
                    raise MailboxError('network')
                try:
                    outcomes = [self.inbox.ingest(bodies[0], provider, event_uid=event)
                                for provider in DEFAULT_SENDERS]
                except Exception:
                    raise MailboxError('storage') from None
                accepted = any(outcome['status'] == 'accepted' for outcome in outcomes)
                self._checkpoint(validity, uid, event, 'accepted' if accepted else 'unmatched')
                result['received'] += 1
                result['accepted'] += int(accepted)
            return result
        except MailboxError:
            raise
        except Exception:
            raise MailboxError('network') from None
        finally:
            if client is not None:
                try: client.logout()
                except Exception: pass
