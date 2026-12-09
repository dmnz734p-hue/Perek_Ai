"""Synthetic VK owner-notification tests; no live community or seller sends."""
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from perekup.core import Store
from perekup.inbox import Inbox
from perekup.runtime import Runtime
from perekup.vk import VKBot


class FakeVK(VKBot):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.calls=[]

    def _api(self,method,**params):
        self.calls.append((method,params))
        return 42


class VKNotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/'data.sqlite')
        self.runtime=Runtime(self.store)
        self.inbox=Inbox(self.runtime,{'drom':['@drom.ru']})
        self.bot=FakeVK(self.runtime,5,7,'SYNTHETIC_TOKEN')

    def candidate(self,number):
        message=EmailMessage()
        message['From']='Synthetic sender <noreply@drom.ru>'
        message['Subject']='PRIVATE-SUBJECT-MUST-NOT-BE-NOTIFIED'
        message.set_content(f'https://auto.drom.ru/volgograd/honda/civic/{12345000+number}.html?private=tracking')
        return self.inbox.ingest(message.as_bytes(),'drom',f'synthetic:{number}')

    def test_owner_notification_dedup_across_restart_and_monotonic_ids(self):
        self.assertTrue(self.bot.notify('notification-1','Synthetic owner notification'))
        self.assertFalse(self.bot.notify('notification-1','Synthetic owner notification'))
        restarted=FakeVK(Runtime(self.store),5,7,'SYNTHETIC_TOKEN')
        self.assertFalse(restarted.notify('notification-1','Synthetic owner notification'))
        self.assertTrue(restarted.notify('notification-2','Another synthetic notification'))
        self.assertEqual(self.bot.calls[0][1]['peer_id'],7)
        self.assertEqual([self.bot.calls[0][1]['random_id'],restarted.calls[0][1]['random_id']],[1,2])

    def test_timeout_unknown_state_never_replays_even_after_restart(self):
        with patch.object(self.bot,'_api',side_effect=TimeoutError('SECRET-MUST-NOT-ESCAPE')):
            with self.assertRaises(RuntimeError) as error:
                self.bot.notify('notification-uncertain','Synthetic owner notification')
        self.assertNotIn('SECRET',str(error.exception))
        self.assertEqual(self.bot.deliveries()[0]['status'],'uncertain')
        restarted=FakeVK(Runtime(self.store),5,7,'SYNTHETIC_TOKEN')
        self.assertFalse(restarted.notify('notification-uncertain','Synthetic owner notification'))
        self.assertEqual(restarted.calls,[])

    def test_parallel_claim_has_one_confirmed_owner_send(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.bot.notify('same','Synthetic'),range(2)))
        self.assertEqual(sorted(results),[False,True])
        self.assertEqual(len(self.bot.calls),1)

    def test_candidate_notifications_are_canonical_unverified_and_durable(self):
        for number in range(7): self.candidate(number)
        self.assertEqual(self.bot.notify_pending_inbox(self.inbox,limit=2),2)
        restarted=FakeVK(Runtime(self.store),5,7,'SYNTHETIC_TOKEN')
        self.assertEqual(restarted.notify_pending_inbox(self.inbox,limit=2),2)
        self.assertEqual(restarted.notify_pending_inbox(self.inbox,limit=2),2)
        self.assertEqual(restarted.notify_pending_inbox(self.inbox,limit=2),1)
        self.assertEqual(restarted.notify_pending_inbox(self.inbox),0)
        for _,params in self.bot.calls+restarted.calls:
            self.assertEqual(params['peer_id'],7)
            self.assertIn('не проверены',params['message'])
            self.assertIn('Переговоры не начаты',params['message'])
            self.assertIn('https://auto.drom.ru/',params['message'])
            for private in ('PRIVATE-SUBJECT','noreply@','private=tracking'):
                self.assertNotIn(private,params['message'])
        self.assertEqual(self.store.all(),[])

    def test_uncertain_candidate_does_not_block_next_notification(self):
        self.candidate(1);self.candidate(2)
        with patch.object(self.bot,'_api',side_effect=TimeoutError()):
            with self.assertRaises(RuntimeError): self.bot.notify_pending_inbox(self.inbox,limit=1)
        restarted=FakeVK(Runtime(self.store),5,7,'SYNTHETIC_TOKEN')
        self.assertEqual(restarted.notify_pending_inbox(self.inbox,limit=1),1)
        self.assertEqual(restarted.notify_pending_inbox(self.inbox),0)
        self.assertEqual({row['status'] for row in restarted.deliveries()},{'uncertain','sent'})

    def test_other_owner_has_independent_notification_scope(self):
        self.candidate(1)
        self.assertEqual(self.bot.notify_pending_inbox(self.inbox),1)
        other=FakeVK(self.runtime,5,8,'SYNTHETIC_TOKEN')
        self.assertEqual(other.notify_pending_inbox(self.inbox),1)
        self.assertEqual(other.calls[0][1]['peer_id'],8)

    def test_active_draft_notification_does_not_mark_seller_message_sent(self):
        listing=self.store.ingest('manual','synthetic','Synthetic vehicle',650000)
        self.runtime.run_once()
        before=self.store.messages(listing)
        self.assertEqual(before[-1]['status'],'draft')
        self.assertEqual(self.bot.notify_pending_drafts(),1)
        self.assertEqual(self.bot.notify_pending_drafts(),0)
        self.assertIn('Не отправлено продавцу',self.bot.calls[0][1]['message'])
        self.assertEqual(self.store.messages(listing),before)
        second=self.store.ingest('manual','synthetic-2','Synthetic vehicle',660000)
        self.runtime.run_once()
        self.store.set_paused(second,True)
        self.assertEqual(self.bot.notify_pending_drafts(),0)

    def test_draft_timeout_claim_is_durable_and_not_a_seller_send(self):
        listing=self.store.ingest('manual','synthetic','Synthetic vehicle',650000)
        self.runtime.run_once()
        with patch.object(self.bot,'_api',side_effect=TimeoutError()):
            with self.assertRaises(RuntimeError): self.bot.notify_pending_drafts()
        restarted=FakeVK(Runtime(self.store),5,7,'SYNTHETIC_TOKEN')
        self.assertEqual(restarted.notify_pending_drafts(),0)
        self.assertEqual(restarted.calls,[])
        self.assertEqual(self.store.messages(listing)[-1]['status'],'draft')

    def test_bad_text_limits_and_unsafe_candidate_url_fail_without_send(self):
        for key,text in [('', 'x'),('ok',''),('ok','x'*3501),('ok','a\x00b')]:
            with self.subTest(key=key,text=text[:10]), self.assertRaises(ValueError):
                self.bot.notify(key,text)
        self.candidate(1)
        with self.store.db() as c:
            c.execute("UPDATE notification_candidates SET url='https://attacker.invalid/steal'")
        with self.assertRaises(ValueError): self.bot.notify_pending_inbox(self.inbox)
        self.assertEqual(self.bot.calls,[])
        self.assertEqual(self.bot.deliveries(),[])

    def test_stop_interrupts_backlog_between_owner_sends(self):
        for number in range(3): self.candidate(number)
        stop=threading.Event()
        original=self.bot._api
        def send(*args,**kwargs):
            stop.set()
            return original(*args,**kwargs)
        with patch.object(self.bot,'_api',side_effect=send):
            self.assertEqual(self.bot.notify_pending_inbox(self.inbox,stop=stop),1)
        self.assertEqual(len(self.bot.calls),1)
        stop.clear()
        self.assertEqual(self.bot.notify_pending_inbox(self.inbox,stop=stop),2)

    def test_run_notifications_opt_in_only_and_preceding_longpoll(self):
        self.candidate(1)
        listing=self.store.ingest('manual','synthetic','Synthetic vehicle',650000)
        self.runtime.run_once()
        stop=threading.Event()
        calls=[]
        def api(method,**params):
            calls.append(method)
            if method=='groups.getLongPollServer':
                return {'server':'https://lp.vk.com/poll','key':'SYNTHETIC_POLL_KEY','ts':'1'}
            return 42
        def poll(request,timeout):
            stop.set()
            return {'ts':'2','updates':[]}
        with patch.object(self.bot,'_api',side_effect=api),patch.object(self.bot,'_json',side_effect=poll):
            self.bot.run(stop)
        self.assertEqual(calls,['groups.getLongPollServer'])
        stop.clear();calls.clear()
        with patch.object(self.bot,'_api',side_effect=api),patch.object(self.bot,'_json',side_effect=poll):
            self.bot.run(stop,inbox=self.inbox,notify_drafts=True)
        self.assertEqual(calls,['groups.getLongPollServer','messages.send','messages.send'])
        self.assertEqual(self.store.messages(listing)[-1]['status'],'draft')
