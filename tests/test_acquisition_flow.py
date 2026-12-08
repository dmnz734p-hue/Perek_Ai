"""Synthetic local acceptance subset. No live platform, model or VK claims."""
import tempfile
import unittest
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.deals import Desk
from perekup.finance import CapitalBook


class AcquisitionFlowTests(unittest.TestCase):
    def test_850_700_780_740_restart_reservation_and_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'data.sqlite'
            store = Store(path)
            runtime = Runtime(store)
            desk = Desk(runtime)
            capital = CapitalBook(runtime)
            i = runtime.import_rows([{'source':'manual-synthetic','external_id':'fixture-850',
                                     'title':'Синтетический пример, не объявление','price':850000}])[0]
            # Four owner-input quantities: resale, costs/reserve, required profit,
            # resulting ceiling 750k. They are NOT market observations.
            store.set_economics(i,900000,50000,100000)
            draft = store.draft(i,'Готовы обсуждать 700000 рублей после проверки?',700000)
            self.assertEqual(store.messages(i)[0]['status'],'draft')
            desk.mark_sent(draft)  # owner attestation, no delivery proof
            store.record_message(i,'seller','Две двери требуют покраски. Отдам за 780000.','s1')
            msg = store.messages(i)[-1]['id']
            # Conservative parser requests isolated price when repair and price
            # are mixed; do not strip source words to manufacture evidence.
            with self.assertRaises(ValueError):
                desk.offer(i,msg,780000,'')
            store.record_message(i,'seller','Отдам за 780000 рублей','s2')
            desk.offer(i,store.messages(i)[-1]['id'],780000,'')
            self.assertEqual(desk.summary(i)['state'],'выше закупочного потолка')
            store.draft(i,'Обсудите 740000 рублей после проверки?',740000)
            store.record_message(i,'seller','За 740000 не отдам','s3')
            with self.assertRaises(ValueError):
                desk.offer(i,store.messages(i)[-1]['id'],740000,'')
            store.record_message(i,'seller','740 тысяч при осмотре','s4')
            desk.offer(i,store.messages(i)[-1]['id'],740000,'')
            self.assertEqual(desk.summary(i)['offer_kind'],'conditional')
            store.record_message(i,'seller','Отдам за 740000 рублей','s5')
            desk.offer(i,store.messages(i)[-1]['id'],740000,'')
            capital.reserve(i,740000)
            restored_store=Store(path)
            restored_runtime=Runtime(restored_store)
            restored_desk=Desk(restored_runtime)
            summary=restored_desk.summary(i)
            self.assertEqual(summary['seller_price'],740000)
            self.assertEqual(summary['profit'],110000)
            self.assertEqual(summary['state'],'перспективное предложение')
            self.assertEqual(CapitalBook(restored_runtime).summary()['reserved'],790000)
            self.assertEqual(restored_desk.kpi()['sent'],1)
            restored_store.record_message(i,'seller','Не пишите больше','s6')
            restored_store.ingest('manual-synthetic','fixture-850','Синтетический пример',700000)
            self.assertEqual(restored_desk.summary(i)['state'],'контакт остановлен')
            with self.assertRaises(ValueError):
                restored_store.draft(i,'Ещё вопрос')
            self.assertEqual(restored_desk.kpi()['sent'],1)
