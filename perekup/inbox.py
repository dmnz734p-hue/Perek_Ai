"""Read-only local notification intake. Links stay unverified candidates.

Sender headers and allowlist matches are heuristics, never authentication.
No mail body, subject, sender mailbox, credential, or filename is persisted.
This service does not fetch listings, invent prices, or contact sellers.
"""
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import hashlib
import os
import re
from pathlib import Path
import stat

from .alert_mail import MAX_MESSAGE_SIZE, SOURCES, listing_alerts
from .core import now

SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS notification_events(
       event_key TEXT PRIMARY KEY, provider TEXT NOT NULL, digest TEXT NOT NULL,
       status TEXT NOT NULL, error_code TEXT, created TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS notification_candidates(
       id INTEGER PRIMARY KEY, provider TEXT NOT NULL, external_id TEXT NOT NULL,
       url TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'unverified',
       first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,UNIQUE(provider,external_id))''',
    '''CREATE TABLE IF NOT EXISTS notification_candidate_events(
       event_key TEXT NOT NULL REFERENCES notification_events(event_key),
       candidate_id INTEGER NOT NULL REFERENCES notification_candidates(id),
       PRIMARY KEY(event_key,candidate_id))''',
    '''CREATE TABLE IF NOT EXISTS notification_jobs(
       candidate_id INTEGER PRIMARY KEY REFERENCES notification_candidates(id),
       kind TEXT NOT NULL CHECK(kind='verify_listing'),
       status TEXT NOT NULL DEFAULT 'pending',created TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS notification_conflicts(
       event_key TEXT NOT NULL REFERENCES notification_events(event_key),
       digest TEXT NOT NULL,error_code TEXT NOT NULL,created TEXT NOT NULL,
       PRIMARY KEY(event_key,digest,error_code))''',
    '''CREATE TABLE IF NOT EXISTS notification_reprocess(
       original_key TEXT NOT NULL REFERENCES notification_events(event_key),
       retry_key TEXT NOT NULL REFERENCES notification_events(event_key),
       revision TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(original_key,revision))''',
    '''CREATE TABLE IF NOT EXISTS notification_cursors(
       directory_key TEXT PRIMARY KEY,last_file_key TEXT NOT NULL,updated TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS notification_file_failures(
       directory_key TEXT NOT NULL,file_key TEXT NOT NULL,error_code TEXT NOT NULL,
       attempts INTEGER NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(directory_key,file_key))''',
)


def _hash(value):
    return hashlib.sha256(value).hexdigest()


class Inbox:
    def __init__(self, runtime, sender_allowlist, *, max_files=50):
        if type(max_files) is not int or not 1 <= max_files <= 1000:
            raise ValueError('Допустимо от 1 до 1000 писем за проход')
        if not isinstance(sender_allowlist, dict) or not sender_allowlist:
            raise ValueError('Нужен явный список отправителей для источников')
        self.senders = {}
        for provider, entries in sender_allowlist.items():
            if provider not in SOURCES or isinstance(entries, (str, bytes)):
                raise ValueError('Некорректная настройка отправителей')
            accepted = set()
            for entry in entries:
                if (not isinstance(entry, str) or entry != entry.strip() or
                    any(ord(char) < 33 or ord(char) > 126 for char in entry)):
                    raise ValueError('Укажите адрес или @домен отправителя')
                value = entry.lower()
                if (value.count('@') != 1 or '.' not in value.split('@')[1] or
                    any(char in value for char in '<>,:;/\\')):
                    raise ValueError('Укажите адрес или @домен отправителя')
                accepted.add(value)
            if not accepted:
                raise ValueError('Список отправителей не может быть пустым')
            self.senders[provider] = accepted
        self.runtime = runtime
        self.store = runtime.store
        self.max_files = max_files
        with self.store.db() as c:
            for statement in SCHEMA: c.execute(statement)

    def _provider(self, provider):
        if provider not in self.senders:
            raise ValueError('Источник уведомлений не настроен')

    def _sender_allowed(self, raw, provider):
        message = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
        headers = message.get_all('From', [])
        if len(headers) != 1: return False
        addresses = getaddresses([str(headers[0])])
        if len(addresses) != 1: return False
        mailbox = addresses[0][1].lower()
        if mailbox.count('@') != 1 or not mailbox.split('@')[0]: return False
        domain = '@' + mailbox.split('@')[1]
        return mailbox in self.senders[provider] or domain in self.senders[provider]

    def _result(self, c, key, *, duplicate=False, status=None, error_code=None):
        event = c.execute('SELECT status,error_code FROM notification_events WHERE event_key=?', (key,)).fetchone()
        ids = [row[0] for row in c.execute('SELECT candidate_id FROM notification_candidate_events WHERE event_key=? ORDER BY candidate_id', (key,))]
        return {'event_key': key, 'status': status or event['status'],
                'error_code': error_code if error_code is not None else event['error_code'],
                'duplicate': duplicate, 'candidate_ids': ids,
                'authentication': 'not_verified'}

    def _ingest(self, c, raw, provider, event_uid):
        digest = _hash(raw)
        identity = digest if event_uid is None else event_uid
        key = _hash((provider + '\0' + identity).encode('utf-8'))
        previous = c.execute('SELECT digest FROM notification_events WHERE event_key=?', (key,)).fetchone()
        if previous:
            if previous[0] == digest: return self._result(c, key, duplicate=True)
            c.execute('INSERT OR IGNORE INTO notification_conflicts VALUES(?,?,?,?)',
                      (key, digest, 'event_uid_content_conflict', now()))
            return self._result(c, key, duplicate=True, status='event_conflict', error_code='event_uid_content_conflict')
        refs = []
        status, error = 'accepted', None
        if len(raw) > MAX_MESSAGE_SIZE:
            status, error = 'oversize', 'message_too_large'
        else:
            try:
                if not self._sender_allowed(raw, provider):
                    status, error = 'rejected_sender', 'sender_not_allowed'
                else:
                    refs = listing_alerts(raw, provider)
                    if not refs: status = 'no_references'
            except Exception:
                # Persist only a code; malformed MIME and parser exception text
                # may contain private content. Storage errors are never caught.
                status, error = 'parse_error', 'notification_parse_failed'
        at = now()
        c.execute('INSERT INTO notification_events VALUES(?,?,?,?,?,?)', (key, provider, digest, status, error, at))
        for ref in refs:
            c.execute('''INSERT OR IGNORE INTO notification_candidates(
                         provider,external_id,url,first_seen,last_seen) VALUES(?,?,?,?,?)''',
                      (ref.provider, ref.listing_id, ref.url, at, at))
            candidate = c.execute('SELECT id,url FROM notification_candidates WHERE provider=? AND external_id=?',
                                  (ref.provider, ref.listing_id)).fetchone()
            if candidate['url'] != ref.url:
                c.execute("UPDATE notification_candidates SET status='needs_review' WHERE id=?", (candidate['id'],))
                c.execute('INSERT OR IGNORE INTO notification_conflicts VALUES(?,?,?,?)',
                          (key, digest, 'listing_url_conflict', at))
            c.execute('UPDATE notification_candidates SET last_seen=? WHERE id=?', (at, candidate['id']))
            c.execute('INSERT OR IGNORE INTO notification_candidate_events VALUES(?,?)', (key, candidate['id']))
            c.execute('INSERT OR IGNORE INTO notification_jobs(candidate_id,kind,created) VALUES(?,?,?)',
                      (candidate['id'], 'verify_listing', at))
        return self._result(c, key)

    def ingest(self, raw, provider, event_uid=None):
        """Commit candidates and event result together; exception means DO NOT ACK.

        IMAP callers must namespace event_uid by account, folder, UIDVALIDITY, UID.
        Matching From headers do not establish DKIM/DMARC authenticity.
        """
        self._provider(provider)
        if not isinstance(raw, bytes): raise ValueError('Ожидаются исходные байты EML')
        if event_uid is not None and (not isinstance(event_uid, str) or not event_uid or len(event_uid) > 1000):
            raise ValueError('Нужен стабильный идентификатор события до 1000 символов')
        with self.store.db() as c:
            return self._ingest(c, raw, provider, event_uid)

    def reprocess(self, raw, provider, event_uid=None, *, revision):
        """Explicit retry after a parser/config revision, preserving failure evidence.

        Use a stable code/config version, not a timestamp or a random retry token.
        The caller must retrieve exactly the original bytes. Conflicting events
        need a separate manual investigation; this method never clears them.
        """
        self._provider(provider)
        if not isinstance(raw, bytes): raise ValueError('Ожидаются исходные байты EML')
        if event_uid is not None and (not isinstance(event_uid, str) or not event_uid or len(event_uid) > 1000):
            raise ValueError('Нужен стабильный идентификатор события до 1000 символов')
        if not isinstance(revision, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', revision):
            raise ValueError('Нужна стабильная версия парсера или настроек до 80 символов')
        digest = _hash(raw)
        identity = digest if event_uid is None else event_uid
        original_key = _hash((provider + '\0' + identity).encode('utf-8'))
        with self.store.db() as c:
            original = c.execute('SELECT digest,status FROM notification_events WHERE event_key=?', (original_key,)).fetchone()
            if not original or original['digest'] != digest:
                raise ValueError('Нужны исходные неизменённые байты зарегистрированного события')
            if original['status'] not in ('parse_error', 'no_references', 'rejected_sender'):
                raise ValueError('Это событие не допускает повторный разбор')
            if c.execute('SELECT 1 FROM notification_conflicts WHERE event_key=?', (original_key,)).fetchone():
                raise ValueError('Конфликт события требует отдельной проверки')
            retry_uid = 'perekup:retry:' + original_key + ':' + revision
            result = self._ingest(c, raw, provider, retry_uid)
            c.execute('INSERT OR IGNORE INTO notification_reprocess VALUES(?,?,?,?)',
                      (original_key, result['event_key'], revision, now()))
            return {**result, 'original_event_key': original_key, 'revision': revision}

    @staticmethod
    def _fingerprint(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    def _read_stable(self, path):
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode): raise ValueError('not_regular_file')
        flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
                 | getattr(os, 'O_NONBLOCK', 0))
        descriptor = os.open(path, flags)
        try:
            opened = os.fstat(descriptor)
            if self._fingerprint(before) != self._fingerprint(opened): raise ValueError('file_changed')
            with os.fdopen(descriptor, 'rb', closefd=False) as source:
                raw = source.read(MAX_MESSAGE_SIZE + 1)
            after = os.fstat(descriptor)
            current = path.lstat()
            if self._fingerprint(before) != self._fingerprint(after) or self._fingerprint(before) != self._fingerprint(current):
                raise ValueError('file_changed')
            return raw
        finally:
            os.close(descriptor)

    def poll_once(self, directory, provider):
        """Bounded rotating scan; no timestamp high-water mark can lose late files.

        A local file is rehashed on its next turn, so edits preserving mtime/size
        are eventually detected. The source file is never moved, marked or deleted.
        """
        self._provider(provider)
        root = Path(directory).resolve(strict=True)
        if not root.is_dir(): raise ValueError('Нужна выделенная папка EML')
        directory_key = _hash((provider + '\0' + str(root)).encode('utf-8'))
        files = []
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.name.lower().endswith('.eml') and entry.is_file(follow_symlinks=False):
                    files.append((_hash(os.fsencode(entry.name)), Path(entry.path)))
                if len(files) > 10000: raise ValueError('Выберите папку не больше чем с 10000 письмами')
        files.sort(key=lambda item: item[0])
        with self.store.db() as c:
            row = c.execute('SELECT last_file_key FROM notification_cursors WHERE directory_key=?', (directory_key,)).fetchone()
        cursor = row[0] if row else ''
        ordered = [item for item in files if item[0] > cursor] + [item for item in files if item[0] <= cursor]
        results = []
        for file_key, path in ordered[:self.max_files]:
            try:
                raw = self._read_stable(path)
            except (OSError, ValueError) as exc:
                code = 'file_changed' if isinstance(exc, ValueError) and str(exc) == 'file_changed' else 'file_unreadable'
                with self.store.db() as c:
                    c.execute('''INSERT INTO notification_file_failures VALUES(?,?,?,?,?)
                                 ON CONFLICT(directory_key,file_key) DO UPDATE SET
                                 error_code=excluded.error_code,attempts=attempts+1,updated=excluded.updated''',
                              (directory_key, file_key, code, 1, now()))
                    self._advance(c, directory_key, file_key)
                results.append({'status': 'file_error', 'error_code': code, 'candidate_ids': []})
                continue
            # Event ingestion and the scan cursor share the transaction. A crash
            # before commit repeats safely; a committed cursor never skips data.
            uid = 'eml:' + directory_key + ':' + file_key + ':' + _hash(raw)
            with self.store.db() as c:
                result = self._ingest(c, raw, provider, uid)
                c.execute('DELETE FROM notification_file_failures WHERE directory_key=? AND file_key=?', (directory_key, file_key))
                self._advance(c, directory_key, file_key)
            results.append(result)
        return {'processed': len(results), 'results': results,
                'candidate_ids': sorted({i for result in results for i in result['candidate_ids']}),
                'network_used': False}

    @staticmethod
    def _advance(c, directory_key, file_key):
        c.execute('''INSERT INTO notification_cursors VALUES(?,?,?)
                     ON CONFLICT(directory_key) DO UPDATE SET
                     last_file_key=excluded.last_file_key,updated=excluded.updated''',
                  (directory_key, file_key, now()))

    def candidates(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000: raise ValueError('Допустимо от 1 до 1000 кандидатов')
        with self.store.db() as c:
            return [{**dict(row), 'authentication': 'not_verified', 'listing_verification': 'not_verified'}
                    for row in c.execute('SELECT * FROM notification_candidates ORDER BY id DESC LIMIT ?', (limit,))]

    def pending(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000: raise ValueError('Допустимо от 1 до 1000 задач')
        with self.store.db() as c:
            return [dict(row) for row in c.execute('''SELECT c.*,j.kind,j.status AS job_status
                   FROM notification_jobs j JOIN notification_candidates c ON c.id=j.candidate_id
                   WHERE j.status='pending' ORDER BY c.id LIMIT ?''', (limit,))]
