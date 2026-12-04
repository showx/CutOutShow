import hashlib
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from accounts import AccountError, AccountStore, LOGIN_WINDOW_SECONDS, SECTION_LABELS, SESSION_SECONDS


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
        user = self.store.create_user("设计师_A", self.password)
        _, first = self.store.login("设计师_A", self.password)
        other = AccountStore(self.path)
        self.assertEqual(other.resolve(first), user)
        same, second = other.login(" 设计师_ａ ", self.password)
        self.assertEqual(same, user)
        self.assertNotEqual(first, second)
        self.assert_status(401, other.login, "设计师_A", self.password.strip())
        self.assert_status(409, other.create_user, "设计师_a", "another password")
        other.logout(first)
        self.assertIsNone(self.store.resolve(first))
        self.assertEqual(self.store.resolve(second), user)
        for value in (None, "", "x" * 64, "０" * 64):
            self.assertIsNone(self.store.resolve(value))
            self.store.logout(value)

    def test_database_contains_salted_hashes_and_no_raw_session_or_password(self):
        for username in ("用户一", "用户二"):
            self.store.create_user(username, self.password)
        _, first = self.store.login("用户一", self.password)
        _, second = self.store.login("用户二", self.password)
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
            self.store.create_user("Tester", self.password)
            user, token = self.store.login("Tester", self.password)
        with patch("accounts.time.time", return_value=1000 + SESSION_SECONDS - 1):
            self.assertEqual(self.store.resolve(token), user)
        with patch("accounts.time.time", return_value=1000 + SESSION_SECONDS):
            self.assertIsNone(self.store.resolve(token))

    def test_parallel_creation_of_normalized_name_creates_one_account(self):
        def create(username):
            try:
                self.store.create_user(username, self.password)
                return 201
            except AccountError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(create, ["用户Ａ", "用户a"]), [201, 409])

    def test_only_one_first_admin_can_be_created_and_existing_user_cannot_be_promoted(self):
        original = self.store.create_user("Admin", self.password)
        self.assert_status(409, self.store.create_first_admin, "Ａdmin", "other-password")
        self.assertEqual(self.store.login("admin", self.password)[0], original)

        def initialize(name):
            try:
                return AccountStore(self.path).create_first_admin(name, self.password)["role"]
            except AccountError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(initialize, ["manager", "owner"]), ["admin", 409])

    def test_upgrade_keeps_existing_session_and_password_without_admin_rights(self):
        old_db = self.path.with_name("old.sqlite3")
        # Recreate the previous schema with one account and an active session.
        salt = b"legacy-user-salt"
        digest = hashlib.pbkdf2_hmac("sha256", self.password.encode(), salt, 1000)
        token = "ab" * 32
        with closing(sqlite3.connect(old_db)) as db, db:
            db.executescript("""
                CREATE TABLE account_users (
                    id INTEGER PRIMARY KEY, username TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL, rounds INTEGER NOT NULL, password_hash BLOB NOT NULL);
                CREATE TABLE account_sessions (
                    token_hash BLOB PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES account_users(id),
                    expires_at INTEGER NOT NULL);
            """)
            db.execute("INSERT INTO account_users VALUES (7, 'Alice', 'alice', ?, 1000, ?)", (salt, digest))
            db.execute("INSERT INTO account_sessions VALUES (?, 7, 4102444800)",
                       (hashlib.sha256(token.encode()).digest(),))
        store = AccountStore(old_db)
        expected = {"id": 7, "username": "Alice", "role": "user", "permissions": list(SECTION_LABELS)}
        self.assertEqual(store.resolve(token), expected)
        self.assertEqual(store.login("Alice", self.password)[0], expected)
        self.assertEqual(store.create_first_admin("owner", self.password)["role"], "admin")
        self.assertNotIn(expected, AccountStore(old_db).list_users())
        self.assert_status(404, store.update_permissions, 7, [])
        self.assertEqual(store.resolve(token), expected)

    def test_upgrade_distinguishes_old_registrations_from_backend_created_accounts(self):
        old_db = self.path.with_name("previous.sqlite3")
        with closing(sqlite3.connect(old_db)) as db, db:
            db.executescript("""
                CREATE TABLE account_users (
                    id INTEGER PRIMARY KEY, username TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL, rounds INTEGER NOT NULL, password_hash BLOB NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user');
                INSERT INTO account_users VALUES (1, 'member', 'member', x'00', 1000, x'00', 'user');
                INSERT INTO account_users VALUES (2, 'owner', 'owner', x'00', 1000, x'00', 'admin');
                INSERT INTO account_users VALUES (3, 'staff', 'staff', x'00', 1000, x'00', 'user');
            """)
        store = AccountStore(old_db)
        staff, admin = store.list_users()
        self.assertEqual((staff["id"], admin["id"]), (3, 2))
        self.assertEqual(staff["permissions"], list(SECTION_LABELS))
        self.assertEqual(admin["permissions"], list(SECTION_LABELS))
        self.assert_status(404, store.update_permissions, 1, ["stamp"])
        self.assert_status(403, store.update_permissions, 2, [])
        store.update_permissions(3, [])
        self.assertEqual(AccountStore(old_db).list_users()[0]["permissions"], [])

    def test_grants_on_an_active_session_are_current_and_specific_to_one_account(self):
        first = self.store.create_user("editor", self.password, ["stamp"])
        second = self.store.create_user("assistant", self.password)
        self.assertEqual(second["permissions"], [])
        self.assertEqual(first["permissions"], ["stamp"])
        _, token = self.store.login("editor", self.password)
        updated = self.store.update_permissions(first["id"], ["upscale", "batch", "batch"])
        self.assertEqual(updated["permissions"], ["batch", "upscale"])
        self.assertEqual(AccountStore(self.path).resolve(token), updated)
        self.assertCountEqual(self.store.list_users(), [updated, second])
        self.store.update_permissions(first["id"], [])
        self.assertEqual(self.store.resolve(token)["permissions"], [])

    def test_permission_validation_is_atomic(self):
        user = self.store.create_user("operator", self.password, ["single"])
        for grants in (None, "single", {}, ["stamp", "admin"], [True], [[]]):
            with self.subTest(grants=grants):
                self.assert_status(400, self.store.create_user, "invalid", self.password, grants)
                self.assert_status(400, self.store.update_permissions, user["id"], grants)
        for bad_id in (True, 0, -1, 2**63, "1", 1.5):
            self.assert_status(400, self.store.update_permissions, bad_id, [])
        self.assert_status(404, self.store.update_permissions, 200, [])
        self.assertEqual(self.store.list_users(), [user])

    def test_login_limit_shared_between_instances_and_expires(self):
        self.store.create_user("设计师A", self.password)
        other = AccountStore(self.path)
        with patch("accounts.MAX_LOGIN_ATTEMPTS", 2), patch("accounts.time.time", return_value=1000):
            self.assert_status(401, self.store.login, "设计师A", "incorrect1")
            self.assert_status(401, other.login, "设计师a", "incorrect2")
            self.assert_status(429, other.login, "设计师Ａ", self.password)
        with patch("accounts.time.time", return_value=1000 + LOGIN_WINDOW_SECONDS):
            self.assertEqual(other.login("设计师A", self.password)[0]["username"], "设计师A")

    def test_invalid_input(self):
        for username in ("", "A", "a" * 33, "two words", "a/b", None):
            self.assert_status(400, self.store.create_user, username, self.password)
        for password in ("", "1234567", None, "x" * 129, "password\ud800"):
            self.assert_status(400, self.store.create_user, "用户", password)


if __name__ == "__main__":
    unittest.main()
