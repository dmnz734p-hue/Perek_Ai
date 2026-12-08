"""Owner director commands: persisted actions, no external messages or obligations."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from perekup.core import Store
from perekup.runtime import Runtime
from perekup.finance import CapitalBook


class DirectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.tmp.name)/'data.sqlite')
        self.runtime=Runtime(self.store)
        self.i=self.store.ingest('manual','solar-1','Solaris',850000)
        self.store.set_economics(self.i,900000,40000,100000)

    def tearDown(self): self.tmp.cleanup()

    def test_explicit_offer_creates_only_structured_draft(self):
        response=self.runtime.command(f'предложи 700 000 по карточке {self.i}','owner:1')
        rows=self.store.messages(self.i)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['status'],'draft')
        self.assertEqual(rows[0]['offer'],700000)
        self.assertIn('700 000',rows[0]['body'])
        self.assertIn('Не отправлено',response)
        self.assertEqual(CapitalBook(self.runtime).summary()['reserved'],0)
        self.assertEqual(self.runtime.settings()['budget'],2000000)

    def test_offer_event_is_idempotent_after_restart_and_concurrently(self):
        def run(_):
            return Runtime(self.store).command(f'предложи 700000 по карточке {self.i}','owner:same')
        with ThreadPoolExecutor(max_workers=2) as pool: responses=list(pool.map(run,range(2)))
        self.assertEqual(responses[0],responses[1])
        self.assertEqual(run(None),responses[0])
        self.assertEqual(len(self.store.messages(self.i)),1)

    def test_ceiling_and_unknown_economics_block_offer(self):
        for value in (0,760001,1000000000001):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.runtime.command(f'предложи {value} по карточке {self.i}')
        unknown=self.store.ingest('manual','unknown','Rio',850000)
        with self.assertRaises(ValueError): self.runtime.command(f'предложи 500000 по карточке {unknown}')
        self.assertEqual(self.store.messages(self.i),[])
        self.assertEqual(self.store.messages(unknown),[])

    def test_free_capital_includes_costs_and_reservations(self):
        other=self.store.ingest('manual','reserved','Rio',1500000)
        self.store.set_economics(other,1900000,100000,100000)
        CapitalBook(self.runtime).reserve(other,1300000)
        # Free capital 600,000, less this car's 40,000 costs => 560,000.
        with self.assertRaises(ValueError): self.runtime.command(f'предложи 560001 по карточке {self.i}')
        self.runtime.command(f'предложи 560000 по карточке {self.i}')
        self.assertEqual(self.store.messages(self.i)[-1]['offer'],560000)

    def test_takeover_pauses_all_vin_listings_and_cancels_drafts(self):
        vin='XTA210990Y1234567'
        self.store.ingest('manual','solar-1','Solaris',850000,vin=vin)
        sibling=self.store.ingest('other','same-car','Solaris',850000,vin=vin)
        self.runtime.command(f'предложи 700000 по карточке {self.i}')
        response=self.runtime.command(f'перехвати карточку {sibling}','owner:takeover')
        self.assertIn('передан владельцу',response)
        self.assertTrue(self.store.get(self.i)['paused'])
        self.assertTrue(self.store.get(sibling)['paused'])
        self.assertEqual(self.store.messages(self.i)[0]['status'],'superseded')
        with self.assertRaises(ValueError): self.runtime.command(f'предложи 700000 по карточке {self.i}')
        self.assertIsNone(self.runtime.run_once())
        self.assertEqual(Runtime(self.store).command(f'перехвати {sibling}','owner:takeover'),response)

    def test_stop_and_seller_refusal_block_director_price(self):
        self.runtime.command('стоп')
        with self.assertRaises(ValueError): self.runtime.command(f'предложи 700000 по карточке {self.i}')
        self.runtime.command('запуск')
        self.store.record_message(self.i,'seller','Не пишите больше')
        with self.assertRaises(ValueError): self.runtime.command(f'предложи 700000 по карточке {self.i}')
        self.assertFalse(any(m['status']=='draft' for m in self.store.messages(self.i)))

    def test_transcript_and_history_keep_original_evidence(self):
        self.store.record_message(self.i,'seller','За 740 не отдам','reply:1')
        self.store.ingest('manual','solar-1','Solaris',800000)
        transcript=self.runtime.command(f'покажи переписку {self.i}')
        self.assertIn('За 740 не отдам',transcript)
        self.assertIn('seller / recorded',transcript)
        history=self.runtime.command(f'история {self.i}')
        self.assertIn('850,000',history)
        self.assertIn('800,000',history)
        self.assertIn('не цены продажи',history)
        self.assertEqual(transcript,self.runtime.command(f'переписка {self.i}'))
        self.assertEqual(history,self.runtime.command(f'покажи историю карточки {self.i}'))

    def test_new_price_supersedes_old_unapproved_draft(self):
        self.runtime.command(f'предложи 700000 по карточке {self.i}')
        self.runtime.command(f'предложи 740000 по карточке {self.i}')
        rows=self.store.messages(self.i)
        self.assertEqual([m['status'] for m in rows],['superseded','draft'])
        with self.assertRaises(ValueError): self.runtime.command(f'предложи 800000 по карточке {self.i}')
        self.assertEqual(self.store.messages(self.i)[-1]['status'],'draft')

    def test_missing_cards_and_unsupported_language_are_explicit(self):
        for cmd in ('переписка 999','история 999','перехвати 999'):
            self.assertEqual(self.runtime.command(cmd),'Карточка не найдена.')
        with self.assertRaises(ValueError): self.runtime.command('предложи 530000 по карточке 999')
        self.assertIn('произвольный язык не реализован',self.runtime.command('найди мне дешёвый солярис'))

    def test_local_purchase_negotiation_850_to_740_preserves_provenance(self):
        from perekup.deals import Desk
        desk=Desk(self.runtime)
        self.runtime.command(f'предложи 700000 по карточке {self.i}','offer:700')
        desk.mark_sent(self.store.messages(self.i)[-1]['id'])
        self.store.record_message(self.i,'seller','780000 окончательно','counter:780')
        counter=self.store.messages(self.i)[-1]['id']
        desk.offer(self.i,counter,780000,'')
        self.assertEqual(desk.summary(self.i)['state'],'выше закупочного потолка')
        self.runtime.command(f'предложи 740000 по карточке {self.i}','offer:740')
        self.assertIn('draft',self.runtime.command(f'переписка {self.i}'))
        self.store.record_message(self.i,'seller','740000 при осмотре','counter:740')
        desk.offer(self.i,self.store.messages(self.i)[-1]['id'],740000,'')
        restarted=Desk(Runtime(self.store)).summary(self.i)
        self.assertEqual(restarted['seller_price'],740000)
        self.assertEqual(restarted['offer_kind'],'conditional')
        self.assertIn('условная цена',restarted['state'])
        self.assertEqual(restarted['original_message'],'740000 при осмотре')
        self.assertEqual(CapitalBook(self.runtime).summary()['reserved'],0)

    def test_vk_owner_command_applies_once_and_does_not_send_to_seller(self):
        from perekup.vk import VKBot
        class OwnerVK(VKBot):
            sent=[]
            def _api(self,method,**params):
                self.sent.append((method,params))
                return 123
        bot=OwnerVK(self.runtime,5,7,'test-only-token')
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':7,'peer_id':7,'id':12,'text':f'предложи 700000 по карточке {self.i}'}}}
        self.assertTrue(bot.handle(event))
        self.assertTrue(OwnerVK(Runtime(self.store),5,7,'test-only-token').handle(event))
        self.assertEqual(len(OwnerVK.sent),1)
        self.assertEqual(OwnerVK.sent[0][1]['peer_id'],7)
        self.assertIn('Не отправлено продавцу',OwnerVK.sent[0][1]['message'])
        self.assertEqual(len(self.store.messages(self.i)),1)
        self.assertEqual(self.store.messages(self.i)[0]['status'],'draft')
