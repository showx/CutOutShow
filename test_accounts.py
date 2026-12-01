import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from accounts import AccountError, AccountStore, LOGIN_WINDOW_SECONDS, SESSION_SECONDS


class AccountTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "data" / "workbench.sqlite3"
        self.store = AccountStore(self.path)
        self.password = " 密码 of my choice "

    def assert_status(self, status, operation, *args):
        with self.assertRaises(AccountError) as error:
            operation(*args)
        self.assertEqual(error.exception.status, status)

    def test_restart_preserves_users_and_sessions_and_logout_revokes_one_session(self):
        user, first = self.store.register("设计师_A", self.password)
        other = AccountStore(self.path)
        self.assertEqual(other.resolve(first), user)
        same, second = other.login(" 设计师_ａ ", self.password)
        self.assertEqual(same, user)
        self.assertNotEqual(first, second)
        self.assert_status(401, other.login, "设计师_A", self.password.strip())
        self.assert_status(409, other.register, "设计师_a", "another password")
        other.logout(first)
        self.assertIsNone(self.store.resolve(first))
        self.assertEqual(self.store.resolve(second), user)
        for value in (None, "", "x" * 64, "０" * 64):
            self.assertIsNone(self.store.resolve(value))
            self.store.logout(value)

    def test_database_contains_salted_hashes_and_no_raw_session_or_password(self):
        _, first = self.store.register("用户一", self.password)
        _, second = self.store.register("用户二", self.password)
        with closing(sqlite3.connect(self.path)) as db:
            credentials = db.execute("SELECT salt, password_hash FROM account_users").fetchall()
            self.assertEqual(len(credentials), 2)
            self.assertNotEqual(credentials[0][0], credentials[1][0])
            self.assertNotEqual(credentials[0][1], credentials[1][1])
            self.assertEqual(db.execute("SELECT count(*) FROM account_sessions").fetchone(), (2,))
        database = self.path.read_bytes()
        for raw_value in (first, second, self.password):
            self.assertNotIn(raw_value.encode(), database)

    def test_fixed_expiry_boundary(self):
        with patch("accounts.time.time", return_value=1000):
            user, token = self.store.register("Tester", self.password)
        with patch("accounts.time.time", return_value=1000 + SESSION_SECONDS - 1):
            self.assertEqual(self.store.resolve(token), user)
        with patch("accounts.time.time", return_value=1000 + SESSION_SECONDS):
            self.assertIsNone(self.store.resolve(token))

    def test_parallel_registration_of_normalized_name_creates_one_account(self):
        def register(username):
            try:
                self.store.register(username, self.password)
                return 201
            except AccountError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(register, ["用户Ａ", "用户a"]), [201, 409])

    def test_login_limit_shared_between_instances_and_expires(self):
        self.store.register("设计师A", self.password)
        other = AccountStore(self.path)
        with patch("accounts.MAX_LOGIN_ATTEMPTS", 2), patch("accounts.time.time", return_value=1000):
            self.assert_status(401, self.store.login, "设计师A", "incorrect1")
            self.assert_status(401, other.login, "设计师a", "incorrect2")
            self.assert_status(429, other.login, "设计师Ａ", self.password)
        with patch("accounts.time.time", return_value=1000 + LOGIN_WINDOW_SECONDS):
            self.assertEqual(other.login("设计师A", self.password)[0]["username"], "设计师A")

    def test_invalid_input(self):
        for username in ("", "A", "a" * 33, "two words", "a/b", None):
            self.assert_status(400, self.store.register, username, self.password)
        for password in ("", "1234567", None, "x" * 129, "password\ud800"):
            self.assert_status(400, self.store.register, "用户", password)


if __name__ == "__main__":
    unittest.main()
