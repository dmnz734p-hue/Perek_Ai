import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime
from perekup.deals import Desk
from perekup.finance import CapitalBook, scenarios


class FinanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/'data.sqlite'
        self.s = Store(self.path)
        self.r = Runtime(self.s)
        self.d = Desk(self.r)
        self.b = CapitalBook(self.r)
        self.r.command('бюджет 1000000')
        self.r.command('подтвердить бюджет 1000000')

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, key, vin=''):
        i = self.s.ingest('manual', key, 'Test', 850000, vin=vin)
        self.s.set_economics(i, 950000, 50000, 100000)
        return i

    def test_reservation_survives_restart_and_includes_costs(self):
        i = self.add('a')
        self.b.reserve(i, 700000)
        self.assertEqual(CapitalBook(Runtime(Store(self.path))).summary()['available'], 250000)
        self.b.reserve(i, 650000)
        self.assertEqual(self.b.summary()['reserved'], 700000)

    def test_same_vin_cannot_double_reserve(self):
        a = self.add('a', 'XWE12345678901234')
        b = self.add('b', 'XWE12345678901234')
        self.b.reserve(a, 700000)
        self.b.reserve(b, 650000)
        self.assertEqual(len(self.b.summary()['reservations']), 1)
        self.b.release(a)
        self.assertEqual(self.b.summary()['available'], 1000000)

    def test_parallel_competing_reservations_cannot_overspend(self):
        ids = [self.add(k) for k in ('a', 'b')]
        def attempt(i):
            try:
                self.b.reserve(i, 700000)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt, ids)), 1)
        self.assertEqual(self.b.summary()['reserved'], 750000)

    def test_new_reservation_blocks_previously_created_draft(self):
        a, b = self.add('a'), self.add('b')
        mid = self.s.draft(b, 'За 700000 рублей готовы обсуждать?', 700000)
        self.b.reserve(a, 700000)
        self.assertEqual(self.d.summary(b)['ceiling'], 200000)
        with self.assertRaises(ValueError):
            self.d.mark_sent(mid)
        with self.assertRaises(ValueError):
            self.s.draft(b, 'За 650000 рублей?', 650000)

    def test_cost_update_reprices_reservation_and_exposes_overcommit(self):
        a = self.add('a')
        self.b.reserve(a, 700000)
        self.s.set_economics(a, 1200000, 400000, 100000)
        d = self.b.summary()
        self.assertEqual(d['reserved'], 1100000)
        self.assertEqual(d['overcommitted'], 100000)
        self.assertEqual(d['available'], 0)

    def test_vin_merge_with_reservation_requires_manual_review(self):
        a = self.add('a')
        self.add('b', 'XWE12345678901234')
        self.b.reserve(a, 700000)
        with self.assertRaises(ValueError):
            self.s.ingest('manual', 'a', 'Test', 850000, vin='XWE12345678901234')
        self.assertEqual(len(self.b.summary()['reservations']), 1)

    def test_four_scenarios_loss_is_not_hidden(self):
        d = scenarios({'asking':640000,'retail':630000,'quick':600000,'exit':500000}, 530000, 40000, 7)
        self.assertEqual(d['retail']['profit'],60000)
        self.assertEqual(d['exit']['profit'],-70000)
        self.assertEqual(d['quick']['profit_per_day'],'4285.71')
        with self.assertRaises(ValueError):
            scenarios({'asking':640000}, 530000, 40000, 0)
