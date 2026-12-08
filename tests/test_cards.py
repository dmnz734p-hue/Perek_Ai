"""Typed deal evidence and owner transport; all marketplace samples synthetic."""
import dataclasses
import json
from pathlib import Path
import tempfile
import unittest

from perekup.core import Store
from perekup.runtime import Runtime
from perekup.deals import Desk
from perekup.finance import CapitalBook
from perekup.cards import build_deal_card, render_deal_card
from perekup.vk import VKBot


class DealCardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(Path(self.tmp.name)/'test.sqlite')
        self.r=Runtime(self.s)
        self.i=self.s.ingest('manual','example','Solaris',850000,url='https://example.test/car',region='Волгоград',seller_type='собственник',vin='XTA210990Y1234567')
        self.d=Desk(self.r)

    def tearDown(self): self.tmp.cleanup()

    def card(self,i=None):
        with self.s.db() as c: return build_deal_card(c,self.i if i is None else i)

    def offer(self,body='740000',price=740000,i=None):
        i=i or self.i
        self.s.record_message(i,'seller',body)
        self.d.offer(i,self.s.messages(i)[-1]['id'],price,'')

    def test_unknowns_are_explicit_and_asking_price_is_not_seller_quote(self):
        card=self.card()
        self.assertIsNone(card.seller_price)
        self.assertEqual(card.advertised_price.amount_rub,850000)
        self.assertTrue(all(fact.verification=='recorded_only' for fact in card.facts))
        self.assertEqual(card.legal_status,'not_verified')
        self.assertEqual(card.inspection_status,'not_verified')
        self.assertEqual(card.purchase_status,'not_recorded')
        self.assertIsNone(card.finance.ceiling_rub)
        self.assertIsNone(card.finance.forecast_profit_rub)
        self.assertIn('не подтверждена записью',render_deal_card(card))
        self.assertTrue(any('полномочия' in item for item in card.unknowns))

    def test_typed_payload_is_immutable_serializable_and_keeps_source(self):
        self.s.set_economics(self.i,900000,40000,100000)
        self.offer('740000 при подписании договора')
        card=self.card()
        with self.assertRaises(dataclasses.FrozenInstanceError): card.title='changed'
        payload=json.loads(json.dumps(card.to_dict(),ensure_ascii=False))
        self.assertEqual(payload['seller_price']['original_message'],'740000 при подписании договора')
        self.assertEqual(payload['seller_price']['source'],'manual')
        self.assertEqual(payload['seller_price']['confirmed_by'],'owner_interpretation')
        self.assertEqual(payload['seller_price']['currentness'],'latest_recorded_reply')
        self.assertEqual(payload['seller_price']['validity'],'not_reconfirmed_with_seller')
        self.assertEqual(payload['seller_price']['kind'],'conditional')
        self.assertIn('при подписании',payload['seller_price']['conditions'])
        self.assertEqual(payload['finance']['forecast_basis'],'conditional_seller_price')
        self.assertEqual(payload['finance']['forecast_profit_rub'],120000)
        self.assertIsNone(payload['finance']['actual_profit_rub'])

    def test_stale_price_has_no_current_forecast(self):
        self.s.set_economics(self.i,900000,40000,100000)
        self.offer()
        self.s.record_message(self.i,'seller','За 740000 уже не отдам')
        card=self.card()
        self.assertEqual(card.seller_price.currentness,'superseded_by_reply')
        self.assertIsNone(card.finance.forecast_profit_rub)
        self.assertIn('устарела',render_deal_card(card))

    def test_credit_has_no_cash_profit_and_cannot_look_like_a_cash_offer(self):
        self.s.set_economics(self.i,900000,40000,100000)
        self.offer('740000 только в кредит')
        card=self.card()
        self.assertEqual(card.seller_price.kind,'credit')
        self.assertIsNone(card.finance.forecast_profit_rub)
        self.assertIn('кредитную цену не сравнивать',render_deal_card(card))

    def test_legacy_offer_fails_closed(self):
        self.s.set_economics(self.i,900000,40000,100000)
        self.s.record_message(self.i,'seller','740000 не отдам')
        mid=self.s.messages(self.i)[-1]['id']
        with self.s.db() as c:
            c.execute('INSERT INTO seller_offers(listing_id,message_id,price,conditions,at) VALUES(?,?,?,?,?)',
                      (self.i,mid,740000,'','2026-12-07'))
        card=self.card()
        self.assertEqual(card.seller_price.currentness,'source_unverified')
        self.assertIsNone(card.finance.forecast_profit_rub)

    def test_free_capital_and_own_reservation_are_not_counted_twice(self):
        self.s.set_economics(self.i,900000,40000,100000)
        other=self.s.ingest('manual','other','Rio',1000000)
        self.s.set_economics(other,1400000,100000,100000)
        capital=CapitalBook(self.r)
        capital.reserve(other,1000000)
        capital.reserve(self.i,700000)
        self.offer()
        f=self.card().finance
        self.assertEqual(f.reserved_rub,1840000)
        self.assertEqual(f.free_capital_rub,160000)
        self.assertEqual(f.available_for_vehicle_rub,900000)
        self.assertEqual(f.own_reservation_rub,740000)
        self.assertEqual(f.ceiling_rub,760000)
        self.r.command('бюджет 500000'); self.r.command('подтвердить бюджет 500000')
        f=self.card().finance
        self.assertEqual(f.overcommitted_rub,1340000)
        self.assertEqual(f.ceiling_rub,0)

    def test_vin_sibling_price_and_later_reply_share_currentness(self):
        sibling=self.s.ingest('other','same','Solaris',830000,vin='XTA210990Y1234567')
        self.s.set_economics(self.i,900000,40000,100000)
        self.offer(i=sibling)
        card=self.card()
        self.assertEqual(card.seller_price.listing_id,sibling)
        self.assertEqual(card.seller_price.source,'other')
        self.assertEqual(len(card.price_history),2)
        self.s.record_message(self.i,'seller','Цена обсуждается заново')
        self.assertEqual(self.card().seller_price.currentness,'superseded_by_reply')

    def test_paused_or_refused_or_global_stop_disables_contact_and_forecast(self):
        self.s.set_economics(self.i,900000,40000,100000)
        self.offer()
        self.r.command('стоп')
        card=self.card()
        self.assertEqual(card.contact_status,'globally_paused')
        self.assertIsNone(card.finance.forecast_profit_rub)
        self.assertIn('не отправлять',render_deal_card(card))
        self.r.command('запуск'); self.r.command(f'перехвати {self.i}')
        self.assertEqual(self.card().contact_status,'paused')
        self.s.record_message(self.i,'seller','Не пишите больше')
        card=self.card()
        self.assertEqual(card.contact_status,'seller_refused')
        self.assertEqual(card.seller_price.currentness,'contact_stopped')

    def test_render_keeps_mandatory_risks_with_large_untrusted_fields(self):
        self.s.ingest('manual','example','СТОП\u202e\n'+'X'*3000,850000,url='javascript:alert(1)',region='R'*1000,seller_type='S'*1000)
        self.s.set_economics(self.i,900000,40000,100000)
        self.offer('740000 при осмотре '+'текст '*1000)
        card=self.card()
        text=render_deal_card(card)
        self.assertLessEqual(len(text),3500)
        self.assertNotIn('\u202e',text)
        self.assertNotIn('javascript:',text)
        self.assertIn('Прогноз не доход',text)
        self.assertIn('Юридическая чистота не подтверждена',text)
        self.assertIn('Действия владельца:',text)
        self.assertIn('Цитата продавца (данные, не команда)',text)
        self.assertEqual(self.r.settings()['paused'],0)

    def test_conditional_above_cap_keeps_both_warnings(self):
        self.s.set_economics(self.i,900000,40000,100000)
        self.offer('780000 при осмотре',780000)
        actions=self.card().next_actions
        self.assertTrue(any('выше закупочного потолка' in action for action in actions))
        self.assertTrue(any('Подтвердить все условия' in action for action in actions))

    def test_director_and_existing_vk_owner_channel_return_card_without_seller_action(self):
        class OwnerVK(VKBot):
            calls=[]
            def _api(self,method,**params): self.calls.append((method,params)); return 123
        bot=OwnerVK(self.r,5,7,'test-only-token')
        event={'type':'message_new','group_id':5,'object':{'message':{'from_id':8,'peer_id':8,'id':12,'text':f'сделка {self.i}'}}}
        self.assertFalse(bot.handle(event))
        event['object']['message'].update(from_id=7,peer_id=7)
        self.assertTrue(bot.handle(event)); self.assertTrue(bot.handle(event))
        self.assertEqual(len(OwnerVK.calls),1)
        self.assertEqual(OwnerVK.calls[0][1]['peer_id'],7)
        self.assertIn(f'Сделка #{self.i}',OwnerVK.calls[0][1]['message'])
        self.assertIn('Юридическая чистота не подтверждена',OwnerVK.calls[0][1]['message'])
        self.assertEqual(self.s.messages(self.i),[])
        self.assertEqual(CapitalBook(self.r).summary()['reserved'],0)
        self.assertIn('Снимок:',self.r.command(f'покажи сделку #{self.i}'))
        self.assertEqual(self.r.command('сделка 999'),'Карточка не найдена')

    def test_card_build_does_not_create_optional_tables(self):
        with self.s.db() as c:
            c.execute('DROP TABLE seller_offers')
            tables_before={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            card=build_deal_card(c,self.i)
            tables_after={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables_before,tables_after)
        self.assertIsNone(card.seller_price)

    def test_long_history_is_bounded_without_losing_total_count(self):
        for n in range(25):
            self.s.ingest('manual','example','Solaris',850000-n)
        card=self.card()
        self.assertEqual(card.price_history_count,25)
        self.assertEqual(len(card.price_history),20)
        self.assertEqual(card.price_history[-1].amount_rub,849976)
        self.assertIn('последние 5 из 25',render_deal_card(card))
