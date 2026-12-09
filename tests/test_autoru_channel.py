"""Synthetic documented API responses only; no live account or seller traffic."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError

from perekup.core import Store
from perekup.runtime import Runtime
from perekup.autoru_channel import AutoruChannel, BASE, MAX_RESPONSE


class Response:
    def __init__(self,value): self.raw=value if isinstance(value,bytes) else json.dumps(value).encode()
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,limit): return self.raw[:limit]


class FakeOpener:
    def __init__(self,rooms,messages): self.rooms=rooms; self.messages=messages; self.calls=[]
    def open(self,request,timeout):
        self.calls.append((request,timeout))
        if '/chat/room/light?' in request.full_url: return Response({'status':'SUCCESS','rooms':self.rooms})
        return Response({'status':'SUCCESS','messages':self.messages})


class AutoruInboundTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(Path(self.tmp.name)/'db')
        self.r=Runtime(self.s)
        self.i=self.s.ingest('auto.ru','12345678','Synthetic Rio',850000,url='https://auto.ru/cars/used/sale/kia/rio/12345678-aabbccdd/')
        self.room={'id':'room-1','me':'buyer','users':[{'id':'buyer'},{'id':'seller'}],
                   'subject':{'offer':{'source':{'category':'cars','id':'12345678-aabbccdd'}}}}
        self.messages=[{'id':'msg-1','room_id':'room-1','author':'seller','created':'2026-12-09T08:00:00Z',
                        'payload':{'content_type':'TEXT_PLAIN','value':'740000 при осмотре'},'me':False}]
        self.channel=AutoruChannel(self.s,'secret-api-token','secret-session',read_enabled=True)
        self.fake=FakeOpener([self.room],self.messages); self.channel._opener=self.fake

    def tearDown(self): self.tmp.cleanup()

    def bind(self):
        self.channel.bind_existing_room('room-1',self.i,verified_offer_id='12345678-aabbccdd',owner_confirmed=True)

    def test_reads_fixed_official_get_endpoints_with_bounded_pagination(self):
        self.assertEqual(self.channel.list_existing_rooms()[0].room_id,'room-1')
        self.assertEqual(self.channel.read_room_messages('room-1',after_message_id='cursor-1',count=1)[0].message_id,'msg-1')
        request,timeout=self.fake.calls[-1]
        self.assertEqual(request.method,'GET')
        self.assertTrue(request.full_url.startswith(BASE+'/chat/message/?'))
        self.assertIn('from=cursor-1',request.full_url)
        self.assertIn('count=1',request.full_url)
        self.assertIn('asc=true',request.full_url)
        self.assertNotIn('secret',request.full_url)
        self.assertEqual(request.get_header('X-authorization'),'secret-api-token')
        self.assertEqual(timeout,20)
        for count in (0,101,True):
            with self.assertRaises(ValueError): self.channel.read_room_messages('room-1',count=count)

    def test_read_requires_explicit_owner_permission_and_has_no_send_method(self):
        disabled=AutoruChannel(self.s,'secret-api-token','secret-session')
        disabled._opener=self.fake
        with self.assertRaises(ValueError): disabled.list_existing_rooms()
        self.assertEqual(self.fake.calls,[])
        self.assertFalse(hasattr(disabled,'send'))
        for path in ('https://attacker.invalid','/chat/message','/auth/login','/chat/room/create'):
            with self.assertRaises(ValueError): self.channel._get(path,{})
        self.assertEqual(self.fake.calls,[])

    def test_mapping_requires_explicit_owner_check_and_exact_official_offer_reference(self):
        with self.assertRaises(ValueError): self.channel.bind_existing_room('room-1',self.i,verified_offer_id='12345678-aabbccdd')
        for offer_id in ('12345678','99999999-aabbccdd'):
            with self.assertRaises(ValueError): self.channel.bind_existing_room('room-1',self.i,verified_offer_id=offer_id,owner_confirmed=True)
        self.room['subject']['offer']['source']['id']='12345678-eeff0011'
        with self.assertRaises(ValueError): self.channel.bind_existing_room('room-1',self.i,verified_offer_id='12345678-eeff0011',owner_confirmed=True)
        self.assertEqual(self.s.messages(self.i),[])

    def test_unmapped_room_cannot_import_or_guess_listing_id(self):
        with self.assertRaises(ValueError): self.channel.receive_replies('room-1')
        self.assertEqual(self.fake.calls,[])
        self.assertEqual(self.s.messages(self.i),[])

    def test_receive_replay_after_restart_creates_one_reply_and_preserves_timestamp(self):
        self.bind()
        first=self.channel.receive_replies('room-1')
        restarted=AutoruChannel(self.s,'secret-api-token','secret-session',read_enabled=True)
        restarted._opener=self.fake
        second=restarted.receive_replies('room-1',after_message_id=first.next_cursor)
        self.assertEqual(first.imported,1)
        self.assertEqual(second.imported,0)
        self.assertEqual(second.duplicate,1)
        rows=self.s.messages(self.i)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['role'],'seller')
        self.assertEqual(rows[0]['body'],'740000 при осмотре')
        self.assertEqual(rows[0]['external_id'],'autoru:owner:room-1:msg-1')
        with self.s.db() as c:
            evidence=c.execute('SELECT * FROM autoru_received_evidence').fetchone()
            self.assertEqual(evidence['source_created'],'2026-12-09T08:00:00Z')
            self.assertEqual(c.execute("SELECT COUNT(*) FROM tasks WHERE kind='reply'").fetchone()[0],1)
        self.assertTrue(all(call[0].method=='GET' for call in self.fake.calls))

    def test_seller_refusal_uses_existing_store_stop_semantics(self):
        self.bind(); self.r.run_once()
        self.messages[0]['payload']['value']='Не пишите больше'
        self.channel.receive_replies('room-1')
        self.assertTrue(self.s.get(self.i)['paused'])
        self.assertEqual(self.s.messages(self.i)[0]['status'],'superseded')
        self.assertIsNone(self.r.run_once())

    def test_edited_message_cannot_be_silently_overwritten(self):
        self.bind(); self.channel.receive_replies('room-1')
        self.messages[0]['payload']['value']='780000 вместо прежней цены'
        with self.assertRaises(ValueError): self.channel.receive_replies('room-1')
        self.assertEqual(self.s.messages(self.i)[0]['body'],'740000 при осмотре')

    def test_mapping_cannot_change_account_participants_or_local_url(self):
        self.bind()
        self.room['me']='seller'
        with self.assertRaises(ValueError): self.channel.receive_replies('room-1')
        self.room['me']='buyer'
        self.s.ingest('auto.ru','12345678','Synthetic Rio',850000,url='https://auto.ru/cars/used/sale/kia/rio/99999999-aabbccdd/')
        with self.assertRaises(ValueError): self.channel.receive_replies('room-1')
        self.assertEqual(self.s.messages(self.i),[])

    def test_own_html_or_unknown_author_messages_are_not_imported_as_seller(self):
        self.bind()
        self.messages[:]=[
            dict(self.messages[0],id='own',author='buyer',me=True),
            dict(self.messages[0],id='html',payload={'content_type':'TEXT_HTML','value':'<p>740000</p>'}),
            dict(self.messages[0],id='outsider',author='other')]
        result=self.channel.receive_replies('room-1')
        self.assertEqual(result.imported,0)
        self.assertEqual(result.ignored_own,1)
        self.assertEqual(result.needs_review,('html','outsider'))
        self.assertIsNone(result.next_cursor)
        self.assertEqual(self.s.messages(self.i),[])

    def test_malformed_or_wrong_room_data_fails_closed(self):
        self.messages[0]['room_id']='different'
        with self.assertRaises(RuntimeError): self.channel.read_room_messages('room-1')
        self.messages[0]['room_id']='room-1'; self.messages[0]['me']=0
        with self.assertRaises(RuntimeError): self.channel.read_room_messages('room-1')
        self.assertEqual(self.s.messages(self.i),[])

    def test_http_and_payload_errors_never_expose_tokens_or_server_body(self):
        class BadOpener:
            def __init__(self,code): self.code=code
            def open(self,request,timeout):
                raise HTTPError(request.full_url,self.code,'secret-api-token secret-session',{},io.BytesIO(b'secret-body'))
        for code in (401,403,429,500):
            self.channel.read_enabled=True
            self.channel._opener=BadOpener(code)
            with self.subTest(code=code),self.assertRaises(RuntimeError) as caught: self.channel.list_existing_rooms()
            self.assertNotIn('secret',str(caught.exception))
            if code in (401,403,429): self.assertFalse(self.channel.read_enabled)
        self.channel.read_enabled=True
        class PayloadOpener:
            def open(self,*args,**kwargs): return Response({'status':'ERROR','error':'secret-session'})
        self.channel._opener=PayloadOpener()
        with self.assertRaises(RuntimeError) as caught: self.channel.list_existing_rooms()
        self.assertNotIn('secret',str(caught.exception))

    def test_oversized_response_and_injected_header_are_rejected(self):
        class LargeOpener:
            def open(self,*args,**kwargs): return Response(b'X'*(MAX_RESPONSE+1))
        self.channel._opener=LargeOpener()
        with self.assertRaises(RuntimeError): self.channel.list_existing_rooms()
        with self.assertRaises(ValueError): AutoruChannel(self.s,'token\r\nInjected: yes','session')
        with self.assertRaises(ValueError): self.channel._get('/chat/room/light',{'redirect':'https://attacker.invalid'})

    def test_secrets_are_not_written_into_database(self):
        self.bind(); self.channel.receive_replies('room-1')
        with self.s.db() as c: dump='\n'.join(c.iterdump())
        self.assertNotIn('secret-api-token',dump)
        self.assertNotIn('secret-session',dump)

    def test_batch_conflict_rolls_back_replies_provenance_and_refusal(self):
        self.bind(); self.channel.receive_replies('room-1')
        old=dict(self.messages[0])
        new=dict(old,id='msg-2',payload={'content_type':'TEXT_PLAIN','value':'Не пишите больше'})
        conflict=dict(old,payload={'content_type':'TEXT_PLAIN','value':'Changed old evidence'})
        self.messages[:]=[new,conflict]
        with self.assertRaises(ValueError): self.channel.receive_replies('room-1')
        self.assertEqual(len(self.s.messages(self.i)),1)
        self.assertFalse(self.s.get(self.i)['paused'])
        with self.s.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM autoru_received_evidence').fetchone()[0],1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM tasks WHERE kind='reply'").fetchone()[0],1)
            self.assertIsNone(c.execute('SELECT 1 FROM contact_stops').fetchone())

    def test_mapping_is_rechecked_after_network_read_before_committing(self):
        self.bind()
        original=self.channel.read_room_messages
        def changed(*args,**kwargs):
            result=original(*args,**kwargs)
            self.s.ingest('auto.ru','12345678','Synthetic Rio',850000,url='https://auto.ru/cars/used/sale/kia/rio/99999999-aabbccdd/')
            return result
        self.channel.read_room_messages=changed
        with self.assertRaises(ValueError): self.channel.receive_replies('room-1')
        self.assertEqual(self.s.messages(self.i),[])

    def test_original_whitespace_is_preserved_in_source_evidence(self):
        self.bind(); original='  740000 при осмотре  '
        self.messages[0]['payload']['value']=original
        self.channel.receive_replies('room-1')
        with self.s.db() as c:
            self.assertEqual(c.execute('SELECT raw_body FROM autoru_received_evidence').fetchone()[0],original)

    def test_simultaneous_receives_are_idempotent_and_keep_one_source_record(self):
        from concurrent.futures import ThreadPoolExecutor
        self.bind()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.channel.receive_replies('room-1'),range(2)))
        self.assertEqual(sum(r.imported for r in results),1)
        self.assertEqual(sum(r.duplicate for r in results),1)
        self.assertEqual(len(self.s.messages(self.i)),1)
        with self.s.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM autoru_received_evidence').fetchone()[0],1)
