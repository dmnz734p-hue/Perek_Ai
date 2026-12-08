"""Synthetic installer fixture; no real user data, account or network access."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.deals import Desk

MARKER = 'PEREKUP_SYNTHETIC_LIFECYCLE_FIXTURE_V1'


def validate_root(root):
    root = root.resolve()
    if not (root / '.perekup-lifecycle-fixture').is_file():
        raise ValueError('Refusing to use a directory without the synthetic fixture marker')
    if (root / '.perekup-lifecycle-fixture').read_text(encoding='ascii').strip() != MARKER:
        raise ValueError('Invalid synthetic fixture marker')
    return root


def hashes(directory):
    return {path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(directory.rglob('*')) if path.is_file()}


def seed(root, evidence):
    root = validate_root(root)
    user_data = root / 'UserData'
    user_data.mkdir(exist_ok=False)
    store = Store(user_data / 'PerekupAI' / 'data.sqlite')
    runtime = Runtime(store)
    desk = Desk(runtime)
    listing = store.ingest('lifecycle-fixture', 'synthetic-1', 'Synthetic lifecycle sentinel', 850000)
    store.set_economics(listing, 900000, 60000, 100000)
    store.record_message(listing, 'seller', 'За 740 тысяч рублей наличными готов обсуждать.')
    message = store.messages(listing)[-1]['id']
    desk.offer(listing, message, 740000, 'Synthetic fixture only')
    store.draft(listing, 'Synthetic unsent draft', 700000)
    store.backup(user_data / 'fixture-backup.sqlite')
    profile = user_data / 'profiles' / 'synthetic' / 'Preferences'
    profile.parent.mkdir(parents=True)
    profile.write_text('{"synthetic": true, "contains_credentials": false}', encoding='utf-8')
    secret = user_data / 'secrets' / 'synthetic-sentinel.bin'
    secret.parent.mkdir()
    secret.write_bytes(b'NO_CREDENTIALS_SYNTHETIC_ONLY\x00\x01\x02')
    (user_data / 'owner-notes.txt').write_text('Synthetic owner data must survive all installer steps.', encoding='utf-8')
    with evidence.open('x', encoding='utf-8') as output:
        json.dump({'kind': 'synthetic-user-data', 'files': hashes(user_data)}, output, indent=2)


def verify(root, evidence):
    root = validate_root(root)
    user_data = root / 'UserData'
    expected = json.loads(evidence.read_text(encoding='utf-8'))
    if expected['kind'] != 'synthetic-user-data' or hashes(user_data) != expected['files']:
        raise ValueError('Synthetic user data changed during installer lifecycle')
    # mode=ro and plain sqlite3 avoid running migrations during the preservation test.
    database = user_data / 'PerekupAI' / 'data.sqlite'
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro&immutable=1', uri=True)) as connection:
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Fixture database integrity failed')
        if connection.execute('SELECT price FROM seller_offers').fetchone()[0] != 740000:
            raise ValueError('Seller price sentinel was not preserved')
        if connection.execute("SELECT count(*) FROM messages WHERE status='draft'").fetchone()[0] != 1:
            raise ValueError('Draft sentinel was not preserved')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('seed', 'verify'))
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--evidence', required=True, type=Path)
    args = parser.parse_args()
    (seed if args.action == 'seed' else verify)(args.root, args.evidence)


if __name__ == '__main__':
    main()
