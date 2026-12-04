import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from accounts import AccountStore
from open_api_store import OpenApiStore


class OpenApiStoreTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workbench.sqlite3"
        self.owner = AccountStore(self.path).create_first_admin("管理员", "strong-password")["id"]
        self.store = OpenApiStore(self.path)

    def test_switch_scopes_restart_and_revocation(self):
        self.assertEqual(self.store.settings(), {"enabled": False})
        with patch("open_api_store.time.time", return_value=1700000000):
            first = self.store.create_key("  CRM  ", self.owner, ["cutout", "stamp"])
        other = OpenApiStore(self.path)
        secret = first.pop("key")
        self.assertTrue(secret.startswith(first["prefix"]))
        self.assertGreater(len(secret) - len(first["prefix"]), 24)
        self.assertEqual(first["name"], "CRM")
        self.assertEqual(first["createdAt"], 1700000000)
        self.assertEqual(other.keys()["keys"], [first])
        self.assertNotIn(secret.encode(), self.path.read_bytes())
        self.assertIsNone(other.authenticate(secret))

        expected = {"owner": self.owner, "scopes": ["cutout", "stamp"]}
        self.assertEqual(self.store.configure({"enabled": True}), {"enabled": True})
        self.assertEqual(other.settings(), {"enabled": True})
        self.assertEqual(other.authenticate(secret), expected)
        second = self.store.create_key("CRM", self.owner, ["upscale"])
        self.assertNotEqual(second["key"], secret)
        other.configure({"enabled": False})
        self.assertIsNone(self.store.authenticate(second["key"]))
        self.assertTrue(other.revoke_key(first["id"]))
        self.assertFalse(other.revoke_key(first["id"]))
        other.configure({"enabled": True})
        self.assertIsNone(self.store.authenticate(secret))
        self.assertEqual(self.store.authenticate(second["key"]), {"owner": self.owner, "scopes": ["upscale"]})

        # A revoke from a stale list must never delete a newly issued credential.
        self.store.revoke_key(second["id"])
        new = self.store.create_key("ERP", self.owner, ["cutout"])
        self.assertNotEqual(second["id"], new["id"])
        self.assertFalse(other.revoke_key(second["id"]))
        self.assertIsNotNone(other.authenticate(new["key"]))

    def test_validation_leaves_configuration_and_credentials_intact(self):
        for payload in ({}, {"enabled": 1}, {"enabled": "false"}, {"enabled": True, "owner": 1}, None):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.store.configure(payload)
        self.assertEqual(self.store.settings(), {"enabled": False})
        for name in (None, "   ", "a" * 65, "one\ntwo", "bad\ud800"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.store.create_key(name, self.owner, ["cutout"])
        for owner in (True, None, 0, 2**63, self.owner + 1):
            with self.subTest(owner=owner), self.assertRaises(ValueError):
                self.store.create_key("test", owner, ["cutout"])
        for scopes in (None, "stamp", [], ["other"], ["stamp", "stamp"], [{"stamp": True}]):
            with self.subTest(scopes=scopes), self.assertRaises(ValueError):
                self.store.create_key("test", self.owner, scopes)
        for bad_id in (True, "1", 0, 2**64):
            with self.subTest(key_id=bad_id), self.assertRaises(ValueError):
                self.store.revoke_key(bad_id)
        self.store.configure({"enabled": True})
        for secret in (None, False, "", "cos_", "cos_" + "a" * 43):
            self.assertIsNone(self.store.authenticate(secret))
        self.assertEqual(self.store.keys()["keys"], [])


if __name__ == "__main__":
    unittest.main()
