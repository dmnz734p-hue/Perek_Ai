"""Side-effect isolated checks shared by source and frozen Windows builds."""
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile
import tkinter

from perekup.core import Store, economics
from perekup.runtime import Runtime


def self_check():
    with tempfile.TemporaryDirectory(prefix='perekup-self-check-') as directory:
        path = Path(directory) / 'smoke.sqlite'
        store = Store(path)
        Runtime(store)
        listing_id = store.ingest('self-check', 'synthetic-1', 'Синтетическая проверка', 850000)
        store.set_economics(listing_id, 900000, 60000, 100000)
        draft_id = store.draft(listing_id, 'Только локальная проверка', 700000)
        if store.messages(listing_id)[0]['status'] != 'draft':
            raise RuntimeError('Draft state verification failed')
        if economics(900000, 700000, 60000, 100000)['profit'] != 140000:
            raise RuntimeError('Financial verification failed')
        reopened = Store(path)
        if reopened.get(listing_id)['price'] != 850000:
            raise RuntimeError('Persistence verification failed')
        backup = Path(directory) / 'backup.sqlite'
        store.backup(backup)
        with closing(sqlite3.connect(backup)) as connection:
            if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Backup integrity verification failed')
    return {
        'kind': 'isolated-local-smoke', 'passed': True,
        'at': datetime.now(timezone.utc).isoformat(),
        'platform': platform.platform(), 'python': platform.python_version(),
        'frozen': bool(getattr(sys, 'frozen', False)), 'sqlite': sqlite3.sqlite_version,
        'tcl': tkinter.Tcl().eval('info patchlevel'),
        'checks': ['temporary SQLite', 'draft is not sent', 'integer economics',
                   'reopen persistence', 'backup integrity', 'Tcl runtime'],
        'not_tested': ['Windows GUI', 'models', 'live integrations', 'VK',
                       'installation', '168-hour stability'],
    }
