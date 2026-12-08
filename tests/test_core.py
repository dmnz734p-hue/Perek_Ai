import tempfile, unittest
from pathlib import Path
from perekup.core import Store, economics

class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.path=Path(self.tmp.name)/'db.sqlite'; self.s=Store(self.path)
    def tearDown(self): self.tmp.cleanup()
    def add(self,price=700000): return self.s.ingest('manual','a1','Honda Accord',price,'https://example.com/a','Волгоград','частный','')
    def test_price_history(self):
        a=self.add(); self.assertEqual(a,self.add()); self.add(650000)
        self.assertEqual([x['price'] for x in self.s.history(a)],[700000,650000])
    def test_economics(self):
        self.assertEqual(economics(640000,530000,40000,70000)['profit'],70000)
        self.assertEqual(economics(640000,530000,40000,70000)['ceiling'],530000)
    def test_invalid_money(self):
        with self.assertRaises(ValueError): economics(100,-1,0,0)
    def test_priority_and_restart(self):
        a=self.add(); self.s.enqueue(a,'review','review-1'); self.s.enqueue(a,'reply','reply-1'); self.s.enqueue(a,'reply','reply-1')
        s=Store(self.path); self.assertEqual(s.next_task()['kind'],'reply'); self.assertEqual(s.next_task()['kind'],'reply')
    def test_manual_takeover(self):
        a=self.add(); self.s.set_paused(a,True)
        with self.assertRaises(ValueError): self.s.draft(a,'Добрый день')
    def test_no_contact(self):
        a=self.add(); self.s.record_message(a,'seller','Не пишите больше')
        with self.assertRaises(ValueError): self.s.draft(a,'Еще вопрос')
    def test_refusal_cannot_be_resumed(self):
        a=self.add(); self.s.record_message(a,'seller','Не пишите больше')
        with self.assertRaises(ValueError): self.s.set_paused(a,False)
    def test_refusal_inherited_by_new_listing(self):
        a=self.s.ingest('manual','x','Kia',500000,'','Волгоград','частный','XWE12345678901234')
        self.s.record_message(a,'seller','Не пишите больше')
        b=self.s.ingest('manual','y','Kia',490000,'','Волгоград','частный','XWE12345678901234')
        with self.assertRaises(ValueError): self.s.draft(b,'Вопрос')
    def test_draft_is_not_sent(self):
        a=self.add(); self.s.draft(a,'Какую цену готовы обсуждать?'); self.assertEqual(self.s.messages(a)[0]['status'],'draft')
    def test_duplicate_vin(self):
        a=self.s.ingest('manual','x','Kia',500000,'','Волгоград','частный','XWE12345678901234')
        b=self.s.ingest('manual','y','Kia',490000,'','Волгоград','частный','XWE12345678901234')
        self.assertEqual(self.s.get(a)['vehicle_id'],self.s.get(b)['vehicle_id'])
    def test_reply_idempotency(self):
        a=self.add(); self.s.record_message(a,'seller','550000',external_id='m1'); self.s.record_message(a,'seller','550000',external_id='m1'); self.assertEqual(len(self.s.messages(a)),1)
    def test_over_ceiling(self):
        a=self.add(); self.s.set_economics(a,640000,40000,70000)
        with self.assertRaises(ValueError): self.s.draft(a,'Предлагаем 550000',550000)
    def test_new_owner_draft_supersedes_previous_suggestion(self):
        a=self.add(); self.s.draft(a,'Какое состояние кузова?'); self.s.draft(a,'Есть фотографии порогов?')
        self.assertEqual([m['status'] for m in self.s.messages(a)],['superseded','draft'])
    def test_late_vin_merge_with_dialog_requires_review(self):
        a=self.s.ingest('manual','x','Kia',500000)
        self.s.ingest('manual','y','Kia',490000,vin='XWE12345678901234')
        self.s.draft(a,'Какое состояние?')
        with self.assertRaises(ValueError): self.s.ingest('manual','x','Kia',500000,vin='XWE12345678901234')
    def test_manual_pause_is_inherited_by_later_vin_listing(self):
        from perekup.runtime import Runtime
        vin='XTA219010N0000001'
        a=self.s.ingest('manual','takeover-a','A',850000,vin=vin)
        runtime=Runtime(self.s);runtime.command(f'перехвати {a}')
        b=runtime.import_rows([dict(source='other',external_id='takeover-b',title='B',price=850000,vin=vin)])[0]
        self.assertTrue(self.s.get(b)['paused'])
        self.assertIsNone(runtime.run_once())
        with self.assertRaises(ValueError): self.s.draft(b,'Есть ли документы?')
        self.s.set_paused(b,False)
        self.assertFalse(self.s.get(a)['paused'])
        self.assertFalse(self.s.get(b)['paused'])

    def test_late_vin_merge_preserves_pause_from_either_vehicle(self):
        for paused_source in (True,False):
            with self.subTest(paused_source=paused_source):
                key='paused-'+str(paused_source)
                vin='XTA219010N000000'+('2' if paused_source else '3')
                a=self.s.ingest('manual',key,'A',850000)
                b=self.s.ingest('other',key,'B',850000,vin=vin)
                self.s.set_paused(a if paused_source else b,True)
                self.s.ingest('manual',key,'A',850000,vin=vin)
                self.assertTrue(self.s.get(a)['paused'])
                self.assertTrue(self.s.get(b)['paused'])
if __name__=='__main__': unittest.main()
