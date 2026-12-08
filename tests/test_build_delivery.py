"""Preservation-test fixture regressions. These do not simulate Windows installation."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('build_fixture', ROOT / 'scripts' / 'build_fixture.py')
fixture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fixture)


class DeliveryFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / '.perekup-lifecycle-fixture').write_text(fixture.MARKER, encoding='ascii')
        self.evidence = self.root / 'fixture-hashes.json'

    def test_roundtrip_preserves_every_synthetic_file(self):
        fixture.seed(self.root, self.evidence)
        before = fixture.hashes(self.root / 'UserData')
        fixture.verify(self.root, self.evidence)
        fixture.verify(self.root, self.evidence)
        self.assertEqual(fixture.hashes(self.root / 'UserData'), before)
        self.assertIn('PerekupAI/data.sqlite', before)
        self.assertIn('fixture-backup.sqlite', before)
        self.assertIn('secrets/synthetic-sentinel.bin', before)

    def test_modified_database_fails_verification(self):
        fixture.seed(self.root, self.evidence)
        (self.root / 'UserData' / 'PerekupAI' / 'data.sqlite').write_bytes(b'damaged')
        with self.assertRaisesRegex(ValueError, 'data changed'):
            fixture.verify(self.root, self.evidence)

    def test_removed_or_added_profile_file_fails_verification(self):
        fixture.seed(self.root, self.evidence)
        profile = self.root / 'UserData' / 'profiles' / 'synthetic' / 'Preferences'
        original = profile.read_bytes()
        profile.unlink()
        with self.assertRaises(ValueError):
            fixture.verify(self.root, self.evidence)
        profile.write_bytes(original)
        extra = profile.with_name('unexpected')
        extra.write_bytes(b'changed lifecycle data')
        with self.assertRaises(ValueError):
            fixture.verify(self.root, self.evidence)

    def test_missing_marker_prevents_fixture_creation(self):
        (self.root / '.perekup-lifecycle-fixture').unlink()
        with self.assertRaises(ValueError):
            fixture.seed(self.root, self.evidence)
        self.assertFalse((self.root / 'UserData').exists())

    def test_existing_fixture_is_never_reseeded(self):
        fixture.seed(self.root, self.evidence)
        before = fixture.hashes(self.root / 'UserData')
        with self.assertRaises(FileExistsError):
            fixture.seed(self.root, self.evidence)
        self.assertEqual(fixture.hashes(self.root / 'UserData'), before)

    def test_non_synthetic_evidence_is_rejected(self):
        fixture.seed(self.root, self.evidence)
        expected = json.loads(self.evidence.read_text(encoding='utf-8'))
        expected['kind'] = 'real-user-data'
        self.evidence.write_text(json.dumps(expected), encoding='utf-8')
        with self.assertRaises(ValueError):
            fixture.verify(self.root, self.evidence)
