import tempfile
import unittest
from pathlib import Path

from perekup.core import Store
from perekup.intake import read_import
from perekup.runtime import Runtime


class CsvIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "db.sqlite")
        self.runtime = Runtime(self.store)

    def inputs(self, body):
        path = self.root / "cars.csv"
        path.write_text(body, encoding="utf-8-sig")
        return read_import(path)

    def test_russian_excel_export_and_repeat_keep_known_data(self):
        listing = self.store.ingest("Дром", "100", "Civic", 510000, region="Волжский",
                                    vin="JHMFA16507S000001")
        rows = self.inputs("Источник;ID;Автомобиль;Цена;Регион\nДром;100;Civic;480 000 ₽;\n")
        for _ in range(2):
            self.assertEqual(self.runtime.import_rows(rows, preserve_missing=True), [listing])
        row = self.store.get(listing)
        self.assertEqual((row["price"], row["region"]), (480000, "Волжский"))
        self.assertEqual(len(self.store.history(listing)), 2)

    def test_quoted_comma_and_explicit_json_compatibility(self):
        rows = self.inputs('source,external_id,title,price\nmanual,001,"Honda, Civic",480000\n')
        self.assertEqual(rows[0]["external_id"], "001")
        self.assertEqual(rows[0]["title"], "Honda, Civic")
        path = self.root / "cars.json"
        path.write_text('[{"source":"manual","external_id":"a","title":"Civic","price":480000}]')
        self.assertEqual(read_import(path)[0]["price"], 480000)

    def test_invalid_headers_duplicate_and_fraction(self):
        for body in (
            "source;external_id;title;price;Цена\na;x;B;100;100\n",
            "source;external_id;title;price\na;x;B;100\na;x;B;200\n",
            "source;external_id;title;price\na;x;B;100.50\n",
            "source;external_id;title;price\na;x;B;100;extra\n",
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.inputs(body)
        self.assertEqual(self.store.all(), [])

    def test_conflicting_last_vin_rolls_back_first_update(self):
        a = self.store.ingest("manual", "a", "Civic", 510000)
        self.store.ingest("manual", "b", "Civic", 520000, vin="JHMFA16507S000001")
        rows = self.inputs("source;external_id;title;price;vin\n"
                           "manual;a;Civic;480000;\nmanual;b;Civic;500000;JHMFA16507S000002\n")
        with self.assertRaises(ValueError):
            self.runtime.import_rows(rows, preserve_missing=True)
        self.assertEqual(self.store.get(a)["price"], 510000)
