"""Read-only service lifecycle with synthetic channel and vault. No live credentials."""
import copy
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch
from perekup.core import Store
from perekup.autoru_channel import ExistingRoom,RoomMessage,ReceiveResult
from perekup.autoru_ui import ReadOnlyAutoruService


class MemoryVault:
    available=True
    def __init__(self): self.values={}
    def save(self,key,value): self.values[key]=copy.deepcopy(value)
    def load(self,key): return copy.deepcopy(self.values.get(key))
    def delete(self,key): return self.values.pop(key,None) is not None


class FakeChannel:
    room=ExistingRoom('room-1','12345678-aabbccdd','buyer',('buyer','seller'))
    calls=[]; fail=False; enter=None; release=None
    def __init__(self,*args,**kwargs): self.account_key='owner'; self.read_enabled=True
    def list_existing_rooms(self):
        if type(self).enter: type(self).enter.set(); type(self).release.wait(3)
        if type(self).fail:
            self.read_enabled=False
            raise RuntimeError('secret-token secret-session upstream failure')
        return (self.room,)
    def read_room_messages(self,room_id,**kwargs):
        return (RoomMessage('m1',room_id,'seller','2026-12-09T08:00:00Z','TEXT_PLAIN','740000 при осмотре',False),)
    def bind_existing_room(self,room_id,listing_id,**kwargs):
        self.calls.append(('bind',room_id,listing_id,kwargs))
    def receive_replies(self,room_id,**kwargs):
        self.calls.append(('receive',room_id,kwargs))
        if type(self).fail: raise RuntimeError('secret-token failure')
        return ReceiveResult(1,1,0,0,(),'m1')


class AutoruServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.store=Store(Path(self.tmp.name)/'db')
        self.vault=MemoryVault(); self.events=queue.Queue(); self.closing=threading.Event()
        self.service=ReadOnlyAutoruService(self.store,self.vault,self.events,self.closing)
        FakeChannel.calls=[]; FakeChannel.fail=False; FakeChannel.enter=None; FakeChannel.release=None
        self.patch=patch('perekup.autoru_ui.AutoruChannel',FakeChannel); self.patch.start()
        self.listing=self.store.ingest('auto.ru','12345678','Synthetic Rio',850000,url='https://auto.ru/cars/used/sale/kia/rio/12345678-aabbccdd/')

    def tearDown(self):
        self.service.stop.set()
        if FakeChannel.release: FakeChannel.release.set()
        if self.service.thread: self.service.thread.join(4)
        self.patch.stop(); self.tmp.cleanup()

    def wait(self,service=None):
        service=service or self.service
        service.thread.join(4); self.assertFalse(service.thread.is_alive())

    def connect(self):
        self.service.connect('secret-token','secret-session'); self.wait()

    def test_only_server_success_confirms_read_access_and_saves_dpapi_settings(self):
        FakeChannel.enter=threading.Event(); FakeChannel.release=threading.Event()
        self.service.connect('secret-token','secret-session')
        self.assertTrue(FakeChannel.enter.wait(1))
        self.assertNotIn('подтверждено сервером',self.service.status)
        self.assertIsNone(self.service.channel)
        self.assertIsNone(self.vault.load('autoru'))
        FakeChannel.release.set(); self.wait()
        self.assertIn('подтверждено сервером',self.service.status)
        self.assertTrue(self.vault.load('autoru')['enabled'])
        self.assertEqual(len(self.service.rooms),1)

    def test_failure_is_redacted_and_disables_auto_resume(self):
        self.vault.save('autoru',{'api_token':'secret-token','session_id':'secret-session','enabled':True})
        FakeChannel.fail=True
        self.service.resume(); self.wait()
        self.assertIsNone(self.service.channel)
        self.assertNotIn('secret',self.service.status)
        self.assertFalse(self.vault.load('autoru')['enabled'])
        restarted=ReadOnlyAutoruService(self.store,self.vault,self.events,self.closing)
        restarted.resume(); self.assertIsNone(restarted.thread)

    def test_resume_needs_prior_explicit_enabled_setting_and_rechecks_server(self):
        self.service.resume(); self.assertIsNone(self.service.thread)
        self.vault.save('autoru',{'api_token':'secret-token','session_id':'secret-session','enabled':False})
        self.service.resume(); self.assertIsNone(self.service.thread)
        self.vault.save('autoru',{'api_token':'secret-token','session_id':'secret-session','enabled':True})
        self.service.resume(); self.wait()
        self.assertIsNotNone(self.service.channel)
        self.assertIn('подтверждено сервером',self.service.status)

    def test_worker_notifies_gui_only_through_main_thread_callbacks(self):
        viewed=[]; main=threading.get_ident()
        self.service._view=lambda:viewed.append(threading.get_ident())
        self.connect()
        self.assertEqual(viewed,[])
        while not self.events.empty():
            kind,value=self.events.get_nowait()
            if kind=='callback': value()
            else: self.assertNotIn('secret',value)
        self.assertTrue(viewed)
        self.assertTrue(all(thread==main for thread in viewed))

    def test_preview_unbound_room_does_not_create_listing_or_reply(self):
        self.connect(); self.service.preview_room('room-1'); self.wait()
        self.assertIn('740000 при осмотре',self.service.preview)
        self.assertEqual(self.store.messages(self.listing),[])
        self.assertEqual(len(self.store.all()),1)
        self.assertEqual(FakeChannel.calls,[])

    def test_exact_card_match_and_explicit_owner_binding_with_durable_cursor(self):
        self.connect(); self.assertEqual(len(self.service.matching_listings(FakeChannel.room)),1)
        with self.assertRaises(ValueError): self.service.bind_and_receive(FakeChannel.room)
        self.service.bind_and_receive(FakeChannel.room,owner_confirmed=True); self.wait()
        self.assertEqual(FakeChannel.calls[-1][2]['after_message_id'],None)
        restarted=ReadOnlyAutoruService(self.store,self.vault,self.events,self.closing)
        restarted.resume(); self.wait(restarted)
        restarted.bind_and_receive(FakeChannel.room,owner_confirmed=True); self.wait(restarted)
        self.assertEqual(FakeChannel.calls[-1][2]['after_message_id'],'m1')
        self.assertEqual(FakeChannel.calls[-1][2]['count'],100)
        self.assertTrue(FakeChannel.calls[-2][3]['owner_confirmed'])
        self.assertEqual(FakeChannel.calls[-2][2],self.listing)

    def test_absent_or_ambiguous_card_cannot_be_faked_or_bound(self):
        self.connect()
        unknown=ExistingRoom('another','99999999-aabbccdd','buyer',('buyer','seller'))
        with self.assertRaises(ValueError): self.service.bind_and_receive(unknown,owner_confirmed=True)
        self.store.ingest('auto.ru','duplicate','Synthetic duplicate',850000,url='https://auto.ru/cars/used/sale/kia/rio/12345678-aabbccdd/')
        with self.assertRaises(ValueError): self.service.bind_and_receive(FakeChannel.room,owner_confirmed=True)
        self.assertEqual(FakeChannel.calls,[])

    def test_forget_during_connect_prevents_late_save_or_connected_state(self):
        FakeChannel.enter=threading.Event(); FakeChannel.release=threading.Event()
        self.service.connect('secret-token','secret-session')
        self.assertTrue(FakeChannel.enter.wait(1))
        self.service.forget(); FakeChannel.release.set(); self.wait()
        self.assertIsNone(self.vault.load('autoru'))
        self.assertIsNone(self.service.channel)
        self.assertNotIn('подтверждено сервером',self.service.status)

    def test_unavailable_dpapi_never_falls_back_to_plaintext_or_starts_network(self):
        self.vault.available=False
        with self.assertRaises(ValueError): self.service.connect('secret-token','secret-session')
        self.assertIsNone(self.service.thread)
        self.assertIsNone(self.vault.load('autoru'))

    def test_busy_or_closing_service_cannot_replace_active_connection(self):
        FakeChannel.enter=threading.Event(); FakeChannel.release=threading.Event()
        self.service.connect('secret-token','secret-session')
        self.assertTrue(FakeChannel.enter.wait(1))
        with self.assertRaises(ValueError): self.service.connect('new','new')
        FakeChannel.release.set(); self.wait()
        self.assertIsNotNone(self.service.channel)
        self.closing.set()
        with self.assertRaises(ValueError): self.service.preview_room('room-1')

    def test_manual_review_or_failed_page_never_advances_durable_cursor(self):
        self.connect(); self.service.bind_and_receive(FakeChannel.room,owner_confirmed=True); self.wait()
        with patch.object(FakeChannel,'receive_replies',return_value=ReceiveResult(1,0,1,0,('unsupported-html',),None)):
            self.service.bind_and_receive(FakeChannel.room,owner_confirmed=True); self.wait()
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT message_id FROM autoru_read_cursors').fetchone()[0],'m1')
        FakeChannel.fail=True
        self.service.bind_and_receive(FakeChannel.room,owner_confirmed=True); self.wait()
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT message_id FROM autoru_read_cursors').fetchone()[0],'m1')
        self.assertNotIn('secret',self.service.status)
        self.assertFalse(self.vault.load('autoru')['enabled'])
