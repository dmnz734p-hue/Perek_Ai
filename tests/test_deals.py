import unittest,tempfile
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.deals import Desk, estimate_market

class DealTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.s=Store(Path(self.tmp.name)/'db'); self.r=Runtime(self.s); self.d=Desk(self.r); self.i=self.s.ingest('manual','1','Accord',700000)
    def tearDown(self): self.tmp.cleanup()
    def test_market(self):
        rows=[(str(i),p) for i,p in enumerate([600000,620000,640000,660000,680000])]
        e=estimate_market(rows); self.assertEqual(e['asking_median'],640000); self.assertEqual(e['count'],5); self.assertLess(e['quick_sale'],e['asking_median'])
    def test_market_insufficient(self):
        with self.assertRaises(ValueError): estimate_market([('x',1),('x',2)])
    def test_offer_evidence(self):
        self.s.set_economics(self.i,640000,30000,70000); self.s.record_message(self.i,'seller','530 000, если после осмотра')
        msg=self.s.messages(self.i)[-1]['id']; self.d.offer(self.i,msg,530000,'после осмотра'); row=self.d.summary(self.i); self.assertEqual(row['profit'],80000); self.assertEqual(row['state'],'перспективное предложение'); self.assertEqual(row['seller_price'],530000)
    def test_no_invented_offer(self):
        self.s.record_message(self.i,'seller','Здравствуйте'); msg=self.s.messages(self.i)[-1]['id']
        with self.assertRaises(ValueError): self.d.offer(self.i,msg,530000,'')
    def test_unknown_cost(self):
        self.s.record_message(self.i,'seller','530000'); self.d.offer(self.i,self.s.messages(self.i)[-1]['id'],530000,''); self.assertIsNone(self.d.summary(self.i)['profit'])
    def test_owner_sent_and_duplicate(self):
        self.r.run_once(); mid=self.s.messages(self.i)[-1]['id']; self.d.mark_sent(mid); self.assertEqual(self.s.messages(self.i)[-1]['status'],'owner_confirmed_sent'); self.d.mark_sent(mid)
    def test_stale_draft(self):
        self.r.run_once(); mid=self.s.messages(self.i)[-1]['id']; self.s.record_message(self.i,'seller','нет');
        with self.assertRaises(ValueError): self.d.mark_sent(mid)
    def test_stopped(self):
        self.r.run_once(); mid=self.s.messages(self.i)[-1]['id']; self.r.command('стоп')
        with self.assertRaises(ValueError): self.d.mark_sent(mid)
    def test_budget_changed(self):
        self.s.set_economics(self.i,900000,0,100000); mid=self.s.draft(self.i,'За 700000?',700000); self.r.command('бюджет 500000'); self.r.command('подтвердить бюджет 500000')
        with self.assertRaises(ValueError): self.d.mark_sent(mid)
    def test_costs(self):
        self.d.cost('покраска','мастер 1',10000); self.d.cost('покраска','мастер 2',12000); self.assertEqual(self.d.cost_summary('покраска')['median'],11000)
    def test_kpi(self):
        self.r.run_once(); self.assertEqual(self.d.kpi()['sent'],0); self.d.mark_sent(self.s.messages(self.i)[-1]['id']); self.assertEqual(self.d.kpi()['sent'],1)
