import os
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.deals import Desk


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.s = Store(self.root/'live.sqlite')
        self.r = Runtime(self.s)
        self.d = Desk(self.r)
        self.i = self.s.ingest('manual','a','Accord',700000)
        self.s.record_message(self.i,'seller','Отдам за 650000', 'm1')
        self.d.offer(self.i,self.s.messages(self.i)[0]['id'],650000,'')

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_restore_preserves_history_offer_and_queue(self):
        backup, restored = self.root/'backup.sqlite', self.root/'restored.sqlite'
        self.s.backup(backup)
        self.s.record_message(self.i,'seller','Новое сообщение', 'm2')
        result = Store.restore_to(backup, restored)
        self.assertEqual(result['counts']['messages'],1)
        s = Store(restored)
        self.assertEqual(Desk(Runtime(s)).summary(self.i)['seller_price'],650000)
        self.assertEqual(s.next_task()['kind'],'reply')
        self.assertEqual(len(self.s.messages(self.i)),2)
        with self.assertRaises(FileExistsError):
            Store.restore_to(backup, self.s.path)

    def test_corrupt_backup_does_not_create_destination(self):
        bad, dest = self.root/'bad.sqlite', self.root/'dest.sqlite'
        bad.write_bytes(b'broken')
        with self.assertRaises(ValueError):
            Store.restore_to(bad,dest)
        self.assertFalse(dest.exists())

    def test_failed_atomic_backup_preserves_previous_copy(self):
        backup = self.root/'backup.sqlite'
        self.s.backup(backup)
        original = backup.read_bytes()
        with patch('perekup.core.os.replace',side_effect=OSError('simulated disk failure')):
            with self.assertRaises(OSError):
                self.s.backup(backup)
        self.assertEqual(backup.read_bytes(),original)
        self.assertEqual(list(self.root.glob('.perekup-backup-*')),[])

    def test_backup_rejects_live_hardlink(self):
        alias = self.root/'alias.sqlite'
        os.link(self.s.path,alias)
        with self.assertRaises(ValueError):
            self.s.backup(alias)

    def test_fake_schema_rejected(self):
        fake = self.root/'fake.sqlite'
        with closing(sqlite3.connect(fake)) as c, c:
            for name in ('vehicles','listings','messages','tasks','audit','price_history','contact_stops'):
                c.execute('CREATE TABLE '+name+'(id INTEGER)')
        with self.assertRaises(ValueError):
            Store.verify_backup(fake)

    def test_second_backup_connection_failure_closes_source_and_temp_files(self):
        original=sqlite3.connect;opened=[]
        def connect(*args,**kwargs):
            if opened: raise sqlite3.OperationalError('simulated destination open failure')
            connection=original(*args,**kwargs);opened.append(connection);return connection
        with patch('perekup.core.sqlite3.connect',side_effect=connect):
            with self.assertRaises(sqlite3.OperationalError): self.s.backup(self.root/'failed.sqlite')
        with self.assertRaises(sqlite3.ProgrammingError): opened[0].execute('SELECT 1')
        self.assertFalse((self.root/'failed.sqlite').exists())
        self.assertEqual(list(self.root.glob('.perekup-backup-*')),[])

    def test_destination_restore_connection_failure_closes_sources(self):
        backup=self.root/'backup.sqlite';self.s.backup(backup)
        original=sqlite3.connect;opened=[]
        def connect(*args,**kwargs):
            if len(opened)==2: raise sqlite3.OperationalError('simulated restore destination failure')
            connection=original(*args,**kwargs);opened.append(connection);return connection
        dest=self.root/'failed.sqlite'
        with patch('perekup.core.sqlite3.connect',side_effect=connect):
            with self.assertRaises(sqlite3.OperationalError): Store.restore_to(backup,dest)
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError): connection.execute('SELECT 1')
        self.assertFalse(dest.exists())

    def test_event_conflict_is_not_silently_discarded(self):
        with self.assertRaises(ValueError):
            self.s.record_message(self.i,'seller','Другое содержимое','m1')
        self.assertEqual(len(self.s.messages(self.i)),1)

    def test_refusal_invalidates_sibling_vin_draft(self):
        a=self.s.ingest('manual','v1','Kia',500000,vin='XWE12345678901234')
        b=self.s.ingest('manual','v2','Kia',500000,vin='XWE12345678901234')
        self.s.draft(a,'Какое состояние кузова?')
        self.s.record_message(b,'seller','Оставьте меня в покое')
        self.assertEqual(self.s.messages(a)[0]['status'],'superseded')
        with self.assertRaises(ValueError):
            self.s.set_paused(a,False)
