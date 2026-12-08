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
        bot.handle(event); self.assertEqual(bot.calls[0][1]['random_id'],bot.calls[1][1]['random_id'])
