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
        msg=self.s.messages(self.i)[-1]['id']; self.d.offer(self.i,msg,530000,'после осмотра'); row=self.d.summary(self.i); self.assertEqual(row['profit'],80000); self.assertEqual(row['state'],'условная цена: требуется подтверждение условий'); self.assertEqual(row['seller_price'],530000)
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
    def test_legacy_inconsistent_sibling_pause_blocks_sent_confirmation(self):
        vin='XTA219010N0000005'
        self.s.ingest('manual','1','Accord',700000,vin=vin)
        sibling=self.s.ingest('other','same','Accord',700000,vin=vin)
        mid=self.s.draft(self.i,'Есть ли документы?')
        with self.s.db() as c: c.execute('UPDATE listings SET paused=1 WHERE id=?',(sibling,))
        with self.assertRaises(ValueError): self.d.mark_sent(mid)
        self.assertEqual(self.s.messages(self.i)[-1]['status'],'draft')
    def test_budget_changed(self):
        self.s.set_economics(self.i,900000,0,100000); mid=self.s.draft(self.i,'За 700000?',700000); self.r.command('бюджет 500000'); self.r.command('подтвердить бюджет 500000')
        with self.assertRaises(ValueError): self.d.mark_sent(mid)
    def test_costs(self):
        self.d.cost('покраска','мастер 1',10000); self.d.cost('покраска','мастер 2',12000); self.assertEqual(self.d.cost_summary('покраска')['median'],11000)
    def test_kpi(self):
        self.r.run_once(); self.assertEqual(self.d.kpi()['sent'],0); self.d.mark_sent(self.s.messages(self.i)[-1]['id']); self.assertEqual(self.d.kpi()['sent'],1)

class PriceInterpretationTests(unittest.TestCase):
    setUp = DealTests.setUp
    tearDown = DealTests.tearDown
    def record_offer(self,body,price=740000,conditions=''):
        self.s.record_message(self.i,'seller',body)
        mid=self.s.messages(self.i)[-1]['id']
        self.d.offer(self.i,mid,price,conditions)
        return self.d.summary(self.i)

    def test_denial_is_not_offer(self):
        for body in ('За 740 не отдам','Не за 740000','740000 не устраивает','Не продам за 740 тыс.','740 мало','Не меньше 740000','Не интересуют ваши 740000'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.record_offer(body)
        self.assertEqual(self.d.kpi()['offers'],0)

    def test_ambiguous_prices_need_clarification(self):
        for body in ('740000?', 'Вы предлагали 740000', 'Раньше было 740000', '740000 в кредит, 800000 наличными', 'Ремонт обошелся 740000'):
            with self.subTest(body=body), self.assertRaises(ValueError): self.record_offer(body)

    def test_currency_variants_preserve_original(self):
        for body in ('740000.', '740000, окончательно', '740 000', '740\u00a0000 рублей', 'Отдам за 740 тыс.', '740к', '740', 'Цена 0,74 млн'):
            with self.subTest(body=body):
                row=self.record_offer(body)
                self.assertEqual(row['seller_price'],740000)
                self.assertEqual(row['offer_kind'],'cash')
                self.assertEqual(row['original_message'],body)

    def test_credit_has_no_cash_profit(self):
        self.s.set_economics(self.i,900000,30000,70000)
        row=self.record_offer('740 только в кредит')
        self.assertEqual(row['offer_kind'],'credit')
        self.assertIsNone(row['profit'])
        self.assertIn('нужна цена наличными',row['state'])
        self.assertIn('только в кредит',row['conditions'])

    def test_condition_cannot_be_erased(self):
        self.s.set_economics(self.i,900000,30000,70000)
        row=self.record_offer('740 при осмотре',740000)
        self.assertEqual(row['offer_kind'],'conditional')
        self.assertIn('при осмотре',row['conditions'])
        self.assertIn('условная цена',row['state'])

    def test_mileage_and_year_are_not_prices(self):
        for body,price in (('Пробег 740000 км',740000),('2008 год',2008000),('Резина 740 мм',740000)):
            with self.subTest(body=body), self.assertRaises(ValueError): self.record_offer(body,price)

    def test_new_reply_invalidates_offer(self):
        self.s.set_economics(self.i,900000,30000,70000)
        self.record_offer('740000')
        self.s.record_message(self.i,'seller','Передумал, цена изменилась')
        self.assertIn('повторного подтверждения',self.d.summary(self.i)['state'])

    def test_legacy_record_not_silently_trusted(self):
        self.s.set_economics(self.i,900000,30000,70000)
        self.s.record_message(self.i,'seller','За 740000 не отдам')
        mid=self.s.messages(self.i)[-1]['id']
        with self.s.db() as c:
            c.execute('INSERT INTO seller_offers(listing_id,message_id,price,conditions,at) VALUES(?,?,?,?,?)',(self.i,mid,740000,'','2026-12-07'))
        row=self.d.summary(self.i)
        self.assertIn('повторная проверка',row['state'])
        self.assertIsNone(row['profit'])

    def test_existing_database_migration_and_reconfirmation(self):
        self.s.record_message(self.i,'seller','740000')
        mid=self.s.messages(self.i)[-1]['id']
        with self.s.db() as c:
            c.execute('DROP TABLE seller_offers')
            c.execute('CREATE TABLE seller_offers(id INTEGER PRIMARY KEY,listing_id INTEGER NOT NULL,message_id INTEGER NOT NULL,price INTEGER NOT NULL,conditions TEXT NOT NULL,at TEXT NOT NULL,UNIQUE(message_id,price))')
            c.execute('INSERT INTO seller_offers VALUES(1,?,?,?,?,?)',(self.i,mid,740000,'','2026-12-07'))
        migrated=Desk(self.r)
        self.assertEqual(migrated.summary(self.i)['offer_kind'],'legacy_unverified')
        migrated.offer(self.i,mid,740000,'')
        self.assertEqual(migrated.summary(self.i)['offer_kind'],'cash')
        self.assertEqual(migrated.kpi()['offers'],1)
        migrated.offer(self.i,mid,740000,'')
        self.assertEqual(migrated.kpi()['offers'],1)

    def test_other_denial_forms_do_not_create_offer(self):
        for body in ('740 не дам', 'не интересует 740', '740000 не дам', '740000 мне не подходит', 'За 740000 нет', '740000 не моя цена'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.record_offer(body)

    def test_arbitrary_conditions_not_cash(self):
        self.s.set_economics(self.i,900000,30000,70000)
        for body in ('740 только при переоформлении', '740000 при подписании договора', '740000 без номеров', '740000 только с вашим самовывозом', '740000 до воскресенья', '740000 после снятия ограничений'):
            with self.subTest(body=body):
                row=self.record_offer(body)
                self.assertEqual(row['offer_kind'],'conditional')
                self.assertIn(body,row['conditions'])
                self.assertNotEqual(row['state'],'перспективное предложение')
