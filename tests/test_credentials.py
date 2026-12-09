"""Vault IO tests simulate a crypto boundary; only native tests attest DPAPI."""
import ctypes
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from perekup.credentials import SecretVault


class SecretVaultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'secrets'
        self.vault = SecretVault(self.path)
        self.records = {}

        def protect(raw, entropy):
            # This is deliberately not encryption. A test-only reversible map
            # isolates filesystem/validation checks from the Windows API.
            key = hashlib.sha256(entropy + raw).digest()
            self.records[(key, entropy)] = raw
            return key

        def unprotect(blob, entropy):
            return self.records[(blob, entropy)]

        for target, implementation in (
                ('_available', lambda: True), ('_protect', protect), ('_unprotect', unprotect)):
            patcher = patch('perekup.credentials.' + target, side_effect=implementation)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_roundtrip_opaque_disk_and_independent_entries(self):
        value = {'password': 'FAKE_TEST_PASSWORD_ONLY', 'host': 'imap.example.invalid', 'label': 'Тест'}
        self.vault.save('mail', value)
        self.vault.save('vk', {'token': 'FAKE_TEST_TOKEN_ONLY'})
        self.assertEqual(self.vault.load('mail'), value)
        self.assertNotIn(value['password'].encode(), (self.path / 'mail.dpapi').read_bytes())
        self.assertTrue(self.vault.delete('vk'))
        self.assertFalse(self.vault.delete('vk'))
        self.assertEqual(self.vault.load('mail'), value)
        self.assertEqual(list(self.path.glob('.vault-*')), [])

    def test_failed_replace_and_fsync_preserve_prior_entry(self):
        self.vault.save('mail', {'password': 'FAKE_OLD'})
        old = (self.path / 'mail.dpapi').read_bytes()
        for target in ('os.replace', 'os.fsync'):
            with self.subTest(target=target), patch('perekup.credentials.' + target, side_effect=OSError('private-value')):
                with self.assertRaises(ValueError) as error:
                    self.vault.save('mail', {'password': 'FAKE_NEW'})
                self.assertNotIn('private-value', str(error.exception))
                self.assertEqual((self.path / 'mail.dpapi').read_bytes(), old)
                self.assertEqual(self.vault.load('mail'), {'password': 'FAKE_OLD'})
                self.assertEqual(list(self.path.glob('.vault-*')), [])

    def test_renamed_corrupt_and_wrong_profile_records_are_rejected(self):
        self.vault.save('mail', {'password': 'FAKE_TEST'})
        (self.path / 'vk.dpapi').write_bytes((self.path / 'mail.dpapi').read_bytes())
        with self.assertRaises(ValueError):
            self.vault.load('vk')
        with patch('perekup.credentials._unprotect', side_effect=OSError('FAKE_TEST')):
            with self.assertRaises(ValueError) as error:
                self.vault.load('mail')
            self.assertNotIn('FAKE_TEST', str(error.exception))
        (self.path / 'mail.dpapi').write_bytes(b'plaintext-token=FAKE_TEST')
        with self.assertRaises(ValueError):
            self.vault.load('mail')

    def test_no_plaintext_fallback_or_platform_file_creation(self):
        with patch('perekup.credentials._available', return_value=False):
            self.assertFalse(self.vault.available)
            self.assertIsNone(self.vault.load('mail'))
            with self.assertRaises(ValueError):
                self.vault.save('mail', {'password': 'FAKE_TEST'})
        self.assertFalse(self.path.exists())

    def test_bad_keys_values_and_oversize_never_create_files(self):
        for name in ('../mail', 'mail/token', '', 'Mail', 'mail.dpapi', 'x' * 49):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.vault.save(name, {})
        for value in ([], {'password': 'x' * 65536}, {'x': float('nan')}, {'x': object()}):
            with self.assertRaises(ValueError):
                self.vault.save('mail', value)
        self.assertFalse(self.path.exists())

    def test_symlink_entry_and_parent_do_not_read_or_modify_target(self):
        outside = Path(self.temp.name) / 'owner-file'
        outside.write_bytes(b'OWNER_SENTINEL')
        self.path.mkdir()
        try:
            (self.path / 'mail.dpapi').symlink_to(outside)
        except OSError:
            self.skipTest('Creating symlinks requires an unavailable Windows privilege')
        for operation in (lambda: self.vault.save('mail', {}),
                          lambda: self.vault.load('mail'), lambda: self.vault.delete('mail')):
            with self.assertRaises(ValueError):
                operation()
        self.assertEqual(outside.read_bytes(), b'OWNER_SENTINEL')
        redirected = Path(self.temp.name) / 'redirected'
        redirected.symlink_to(self.path, target_is_directory=True)
        with self.assertRaises(ValueError):
            SecretVault(redirected).save('vk', {})
        self.assertFalse((self.path / 'vk.dpapi').exists())

    def test_unprotected_record_schema_and_size_validation(self):
        self.vault.save('mail', {})
        for raw in (b'[]', b'{"version":true,"name":"mail","value":{}}',
                    b'{"version":1,"name":"vk","value":{}}', b'x' * 65537):
            with self.subTest(raw=raw[:50]), patch('perekup.credentials._unprotect', return_value=raw):
                with self.assertRaises(ValueError):
                    self.vault.load('mail')


@unittest.skipUnless(os.name == 'nt' and hasattr(ctypes, 'WinDLL'), 'Native Windows DPAPI required')
class NativeDpapiTests(unittest.TestCase):
    def test_current_user_real_dpapi_roundtrip_tamper_and_entropy_binding(self):
        # A synthetic token only. No account is read or contacted.
        with tempfile.TemporaryDirectory() as directory:
            vault = SecretVault(Path(directory) / 'secrets')
            self.assertTrue(vault.available)
            value = {'token': 'PEREKUP_NATIVE_SYNTHETIC_ONLY', 'test': True}
            vault.save('mail', value)
            self.assertEqual(vault.load('mail'), value)
            original = (vault.path / 'mail.dpapi').read_bytes()
            self.assertNotIn(value['token'].encode(), original)
            (vault.path / 'vk.dpapi').write_bytes(original)
            with self.assertRaises(ValueError):
                vault.load('vk')
            altered = bytearray(original)
            altered[-1] ^= 1
            (vault.path / 'mail.dpapi').write_bytes(altered)
            with self.assertRaises(ValueError):
                vault.load('mail')
