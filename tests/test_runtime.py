import tempfile, unittest
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.vk import owner_message

class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.s=Store(Path(self.tmp.name)/'db.sqlite'); self.r=Runtime(self.s)
    def tearDown(self): self.tmp.cleanup()
    def add(self,eid='a',price=850000): return self.s.ingest('manual',eid,'Solaris',price)
    def test_priority_and_draft(self):
        a=self.add(); b=self.add('b'); self.s.record_message(b,'seller','Мотор работает, торг есть')
        result=self.r.run_once(); self.assertEqual(result['listing_id'],b); self.assertEqual(result['kind'],'reply'); self.assertEqual(self.s.messages(b)[-1]['status'],'draft')
    def test_stop_persistent(self):
        self.add(); self.r.command('стоп'); self.assertIsNone(Runtime(self.s).run_once()); self.r.command('запуск'); self.assertIsNotNone(self.r.run_once())
    def test_no_price_without_economics(self):
        a=self.add(); self.r.run_once(); self.assertIsNone(self.s.messages(a)[0]['offer'])
    def test_budget_limit(self):
        a=self.add(); self.s.set_economics(a,3000000,0,100000); self.r.command('бюджет 500000'); self.r.command('подтвердить бюджет 500000'); self.s.record_message(a,'seller','Торг есть'); self.r.run_once(); self.assertLessEqual(self.s.messages(a)[-1]['offer'],500000)
    def test_budget_confirmation(self):
        self.r.command('бюджет 500000'); self.assertEqual(self.r.settings()['budget'],2000000); self.r.command('подтвердить бюджет 500000'); self.assertEqual(self.r.settings()['budget'],500000)
    def test_refusal(self):
        a=self.add(); self.s.record_message(a,'seller','Не пишите больше'); self.assertIsNone(self.r.run_once()); self.assertFalse(any(m['status']=='draft' for m in self.s.messages(a)))
    def test_restart_no_repeat(self):
        a=self.add(); self.r.run_once(); self.assertIsNone(Runtime(self.s).run_once()); self.assertEqual(len(self.s.messages(a)),1)
    def test_market_price_not_hard_filter(self):
        a=self.add(price=2500000); self.assertEqual(self.r.run_once()['listing_id'],a)
    def test_owner_event(self):
        update={'type':'message_new','group_id':5,'object':{'message':{'from_id':7,'peer_id':7,'id':12,'text':'статус'}}}
        self.assertEqual(owner_message(update,5,7),('vk:5:7:12','статус')); self.assertIsNone(owner_message(update,5,8)); update['object']['message']['peer_id']=2000000010; self.assertIsNone(owner_message(update,5,7))
    def test_idempotent_command(self):
        self.assertEqual(self.r.command('стоп','vk:1'),self.r.command('запуск','vk:1')); self.assertTrue(self.r.settings()['paused'])
    def test_import(self):
        rows=[{'source':'manual','external_id':'x','title':'Rio','price':500000}]; self.assertEqual(self.r.import_rows(rows),self.r.import_rows(rows)); self.assertEqual(len(self.s.all()),1)
    def test_counteroffer_is_not_agreed(self):
        a=self.add(); self.s.set_economics(a,900000,40000,100000); self.s.record_message(a,'seller','750000'); self.r.run_once(); self.assertNotIn('согласована', self.r.card(a).lower())
    def test_seller_reply_supersedes_draft(self):
        a=self.add(); self.r.run_once(); self.s.record_message(a,'seller','Да, автомобиль в продаже'); self.assertEqual(self.s.messages(a)[0]['status'],'superseded'); self.r.run_once(); self.assertEqual(self.s.messages(a)[-1]['status'],'draft')
    def test_simultaneous_workers_one_draft(self):
        from concurrent.futures import ThreadPoolExecutor
        a=self.add()
        with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(lambda _:self.r.run_once(),range(2)))
        self.assertEqual(sum(r is not None for r in results),1); self.assertEqual(len(self.s.messages(a)),1)
    def test_vk_only_owner_response(self):
        from perekup.vk import VKBot
        class FakeVK(VKBot):
            def _api(self,method,**params): self.calls.append((method,params)); return 1
        bot=FakeVK(self.r,5,7,'test-token'); bot.calls=[]
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':8,'peer_id':8,'id':10,'text':'стоп'}}}
        self.assertFalse(bot.handle(event)); self.assertEqual(bot.calls,[]); self.assertFalse(self.r.settings()['paused'])
        event['object']['message'].update(from_id=7,peer_id=7)
        self.assertTrue(bot.handle(event)); self.assertTrue(self.r.settings()['paused']); self.assertEqual(bot.calls[0][1]['peer_id'],7)
        bot.handle(event); self.assertEqual(len(bot.calls),1); self.assertEqual(bot.deliveries()[0]['status'],'sent')

    def test_discovery_cannot_starve_and_streak_survives_restart(self):
        discovery=self.add('discovery')
        for n in range(7):
            i=self.add(str(n)); self.s.record_message(i,'seller','Торг есть')
        for _ in range(5): self.assertEqual(Runtime(self.s).run_once()['kind'],'reply')
        result=Runtime(self.s).run_once()
        self.assertEqual(result['kind'],'new'); self.assertEqual(result['listing_id'],discovery)

    def test_latest_reply_overrides_old_willingness_to_bargain(self):
        i=self.add(); self.s.set_economics(i,900000,40000,100000)
        self.s.record_message(i,'seller','Торг есть')
        self.s.record_message(i,'seller','Торга нет')
        self.r.run_once()
        self.assertIsNone(self.s.messages(i)[-1]['offer'])

    def test_concrete_price_does_not_trigger_repeated_price_question(self):
        i=self.add(); self.s.record_message(i,'seller','Отдам за 740 тысяч')
        result=self.r.run_once()
        self.assertIsNone(result['draft_id']); self.assertIn('проверка владельцем',result['reason'])

    def test_vk_unknown_send_is_never_replayed_after_restart(self):
        from perekup.vk import VKBot
        class LostResponse(VKBot):
            calls=0
            def _api(self,*args,**kwargs):
                type(self).calls+=1
                raise TimeoutError('secret token must not escape')
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':7,'peer_id':7,'id':90,'text':'стоп'}}}
        bot=LostResponse(self.r,5,7,'test-token')
        with self.assertRaisesRegex(RuntimeError,'неизвестен') as caught: bot.handle(event)
        self.assertNotIn('secret',str(caught.exception))
        self.assertEqual(bot.deliveries()[0]['status'],'uncertain')
        restarted=LostResponse(Runtime(self.s),5,7,'test-token'); self.assertTrue(restarted.handle(event))
        self.assertEqual(LostResponse.calls,1); self.assertTrue(self.r.settings()['paused'])

    def test_vk_parallel_duplicate_event_sends_once(self):
        from perekup.vk import VKBot
        from concurrent.futures import ThreadPoolExecutor
        class FakeVK(VKBot):
            calls=0
            def _api(self,*args,**kwargs): type(self).calls+=1; return 123
        bot=FakeVK(self.r,5,7,'test-token')
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':7,'peer_id':7,'id':91,'text':'статус'}}}
        with ThreadPoolExecutor(max_workers=2) as pool: list(pool.map(lambda _:bot.handle(event),range(2)))
        self.assertEqual(FakeVK.calls,1); self.assertEqual(bot.deliveries()[0]['external_id'],123)

    def test_vk_claim_left_by_crash_is_not_replayed(self):
        from perekup.vk import VKBot
        bot=VKBot(self.r,5,7,'test-token')
        with self.s.db() as c:
            c.execute("INSERT INTO vk_deliveries VALUES(?,?,?,?,?,?)",('vk:5:7:92','sending',1,'answer',None,'2026-12-08'))
        bot._api=lambda *a,**kw: self.fail('must not send after uncertain crash')
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':7,'peer_id':7,'id':92,'text':'статус'}}}
        self.assertTrue(bot.handle(event))

    def test_vk_invalid_command_returns_error_without_stopping_bot(self):
        from perekup.vk import VKBot
        class FakeVK(VKBot):
            answer=None
            def _api(self,method,**params): self.answer=params['message']; return 1
        bot=FakeVK(self.r,5,7,'test-token')
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':7,'peer_id':7,'id':93,'text':'бюджет 0'}}}
        self.assertTrue(bot.handle(event)); self.assertIn('не выполнена',bot.answer)
        self.assertEqual(self.r.settings()['budget'],2000000)

    def test_owner_auth_rejects_boolean_ids(self):
        event={'type':'message_new','group_id':True,'object':{'message':{'from_id':True,'peer_id':True,'id':94,'text':'стоп'}}}
        self.assertIsNone(owner_message(event,1,1))

    def test_vk_monotonic_ids_replace_known_hash_collision(self):
        from perekup.vk import VKBot
        class FakeVK(VKBot):
            calls=[]
            def _api(self,method,**params): self.calls.append(params['random_id']); return 123
        def event(mid):
            return {'type':'message_new','group_id':1,'object':{'message':{'from_id':1,'peer_id':1,'id':mid,'text':'статус'}}}
        FakeVK(self.r,1,1,'test-token').handle(event(16148))
        FakeVK(Runtime(self.s),1,1,'test-token').handle(event(65167))
        self.assertEqual(FakeVK.calls,[1,2])

    def test_vk_random_id_exhaustion_fails_closed(self):
        from perekup.vk import VKBot
        class FakeVK(VKBot):
            calls=[]
            def _api(self,method,**params): self.calls.append(params['random_id']); return 123
        bot=FakeVK(self.r,5,7,'test-token')
        with self.s.db() as c: c.execute('UPDATE vk_delivery_sequence SET next_id=2147483647')
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':7,'peer_id':7,'id':101,'text':'статус'}}}
        bot.handle(event)
        event['object']['message']['id']=102
        with self.assertRaisesRegex(RuntimeError,'Исчерпаны'): bot.handle(event)
        self.assertEqual(FakeVK.calls,[2147483647])
        self.assertEqual(len(bot.deliveries()),1)

    def test_vk_longpoll_rejects_malformed_metadata_and_results(self):
        from perekup.vk import VKBot
        for info in (None,[],{}, {'server':'https://vk.com/poll','key':'secret','ts':True},
                     {'server':'https://vk.com:BAD/poll','key':'secret','ts':'1'},
                     {'server':'https://vk.com.attacker.invalid/poll','key':'secret','ts':'1'}):
            with self.subTest(info=info), self.assertRaises(RuntimeError) as caught: VKBot._poll_info(info)
            self.assertNotIn('secret',str(caught.exception))
        for result in (None,[],{}, {'ts':'1','updates':{}}, {'ts':'1','updates':[None]},
                       {'ts':True,'updates':[]}, {'failed':True,'ts':'1'}, {'failed':4}, {'failed':1}):
            with self.subTest(result=result), self.assertRaises(RuntimeError): VKBot._poll_result(result)
        VKBot._poll_info({'server':'https://lp.vk.com/poll','key':'secret','ts':'1'})
        for result in ({'ts':'2','updates':[]},{'failed':1,'ts':'3'},{'failed':2},{'failed':3}):
            VKBot._poll_result(result)
