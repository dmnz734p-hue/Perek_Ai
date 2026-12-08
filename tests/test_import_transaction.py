"""A failed batch must not leave an apparently successful partial search import."""
import tempfile
import unittest
from pathlib import Path
from perekup.core import Store
from perekup.runtime import Runtime


class ImportTransactionTests(unittest.TestCase):
    def test_late_invalid_row_rolls_back_prior_listing_and_price_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'data.sqlite'); runtime=Runtime(store)
            i=store.ingest('manual','existing','Test',850000)
            before=store.history(i)
            rows=[{'source':'manual','external_id':'existing','title':'Test','price':700000},
                  {'source':'manual','external_id':'new','title':'New','price':600000},
                  {'source':'manual','external_id':'broken','title':'Broken','price':-1}]
            with self.assertRaises(ValueError): runtime.import_rows(rows)
            self.assertEqual(store.get(i)['price'],850000)
            self.assertEqual(store.history(i),before)
            self.assertEqual(len(store.all()),1)
            with store.db() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],1)

    def test_successful_batch_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'data.sqlite'); runtime=Runtime(store)
            rows=[{'source':'manual','external_id':str(n),'title':'Test','price':850000} for n in range(3)]
            self.assertEqual(runtime.import_rows(rows),runtime.import_rows(rows))
            self.assertEqual(len(store.all()),3)

    def test_structured_field_must_be_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'data.sqlite'); runtime=Runtime(store)
            for field in ('vin','url','region','seller_type'):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    runtime.import_rows([dict(source='manual',external_id='x',title='Test',price=100,**{field:[]})])
            self.assertEqual(store.all(),[])
