"""Persistent accounts and revocable login sessions for the workbench."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path

from pagination import PAGE_SIZE, clamp_page
from preview_runtime import runtime_directory


SESSION_SECONDS = 30 * 24 * 60 * 60
PASSWORD_ROUNDS = 600_000
LOGIN_WINDOW_SECONDS = 5 * 60
MAX_LOGIN_ATTEMPTS = 8
SECTION_LABELS = {
    "single": "单张抠图",
    "batch": "批量抠图",
    "upscale": "高清放大",
    "stamp": "自动盖章",
    "history": "历史记录",
}
_TOKEN = re.compile(r"[0-9a-f]{64}")
_UNSPECIFIED = object()


def default_database_path():
    return Path(os.environ.get("CUTOUT_HISTORY_DB") or runtime_directory() / "data" / "history.sqlite3")


class AccountError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _credentials(username, password):
    if isinstance(username, str):
        username = unicodedata.normalize("NFKC", username).strip()
    if not isinstance(username, str) or not 2 <= len(username) <= 32 or not all(
        char.isalnum() or char in "_-" for char in username
    ):
        raise AccountError(400, "用户名需要 2–32 个字符，可使用中文、字母、数字、下划线和短横线。")
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise AccountError(400, "密码需要 8–128 个字符。")
    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError as error:
        raise AccountError(400, "密码包含无效字符。") from error
    return username, username.casefold(), encoded


def _token_digest(token):
    if isinstance(token, str) and _TOKEN.fullmatch(token):
        return hashlib.sha256(token.encode("ascii")).digest()
    return None


def _section_grants(permissions):
    if not isinstance(permissions, list) or any(
        not isinstance(section, str) or section not in SECTION_LABELS for section in permissions
    ):
        raise AccountError(400, "请选择有效的栏目权限。")
    return [section for section in SECTION_LABELS if section in permissions]


def _public_user(row):
    user = {key: row[key] for key in ("id", "username", "role")}
    # NULL on a non-admin row identifies an account from the public-registration version.
    if row["role"] == "admin" or row["permissions"] is None:
        user["permissions"] = list(SECTION_LABELS)
    else:
        user["permissions"] = json.loads(row["permissions"])
    return user


class AccountStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Bound password derivations on the threaded HTTP server.
        self._workers = threading.BoundedSemaphore(2)
        self._dummy_salt = secrets.token_bytes(16)
        with self._database() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS account_users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL,
                    name_key TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL,
                    rounds INTEGER NOT NULL,
                    password_hash BLOB NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
                    permissions TEXT
                );
                CREATE TABLE IF NOT EXISTS account_sessions (
                    token_hash BLOB PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES account_users(id),
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS account_sessions_expiry ON account_sessions(expires_at);
                CREATE TABLE IF NOT EXISTS account_login_limits (
                    name_key TEXT PRIMARY KEY,
                    attempts INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS account_limits_expiry ON account_login_limits(expires_at);
            """)
            # Serialize the legacy schema check with other starting processes.
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(account_users)")}
            if "role" not in columns:
                db.execute("""ALTER TABLE account_users ADD COLUMN role TEXT NOT NULL
                              DEFAULT 'user' CHECK (role IN ('user', 'admin'))""")
            if "permissions" not in columns:
                db.execute("ALTER TABLE account_users ADD COLUMN permissions TEXT")
                # In the backend-only version, only an authenticated admin could create
                # users. Earlier public registrations therefore precede the first admin.
                db.execute("""UPDATE account_users SET permissions = ?
                              WHERE role = 'user' AND id > (SELECT MIN(id) FROM account_users WHERE role = 'admin')""",
                           (json.dumps(list(SECTION_LABELS)),))

    @contextmanager
    def _database(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    @contextmanager
    def _hash_slot(self):
        if not self._workers.acquire(blocking=False):
            raise AccountError(429, "账号服务正忙，请稍后重试。")
        try:
            yield
        finally:
            self._workers.release()

    @staticmethod
    def _new_session(db, user_id):
        now = int(time.time())
        token = secrets.token_hex(32)
        db.execute("DELETE FROM account_sessions WHERE expires_at <= ?", (now,))
        db.execute("INSERT INTO account_sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                   (_token_digest(token), user_id, now + SESSION_SECONDS))
        user = db.execute("SELECT id, username, role, permissions FROM account_users WHERE id = ?", (user_id,)).fetchone()
        return _public_user(user), token

    def create_user(self, username, password, permissions=_UNSPECIFIED):
        grants = [] if permissions is _UNSPECIFIED else _section_grants(permissions)
        return self._create_account(username, password, "user", grants)

    def create_first_admin(self, username, password):
        return self._create_account(username, password, "admin", list(SECTION_LABELS))

    def _create_account(self, username, password, role, grants):
        username, name_key, encoded = _credentials(username, password)
        salt = secrets.token_bytes(16)
        with self._hash_slot():
            digest = hashlib.pbkdf2_hmac("sha256", encoded, salt, PASSWORD_ROUNDS)
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            if role == "admin" and db.execute("SELECT 1 FROM account_users WHERE role = 'admin' LIMIT 1").fetchone():
                raise AccountError(409, "管理员账号已初始化。")
            cursor = db.execute("""
                INSERT INTO account_users(username, name_key, salt, rounds, password_hash, role, permissions)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name_key) DO NOTHING
            """, (username, name_key, salt, PASSWORD_ROUNDS, digest, role, json.dumps(grants)))
            if not cursor.rowcount:
                raise AccountError(409, "这个用户名已被使用。")
            db.execute("DELETE FROM account_login_limits WHERE name_key = ?", (name_key,))
            return {"id": cursor.lastrowid, "username": username, "role": role, "permissions": grants}

    def list_users(self):
        with self._database() as db:
            return [_public_user(row) for row in db.execute("""
                SELECT id, username, role, permissions FROM account_users
                WHERE role = 'admin' OR permissions IS NOT NULL ORDER BY id DESC
            """)]

    def list_user_page(self, page):
        with self._database() as db:
            db.execute("BEGIN")
            counts = db.execute("""
                SELECT COUNT(*) AS total,
                       COUNT(CASE WHEN role = 'admin' THEN 1 END) AS managerCount,
                       COUNT(CASE WHEN role != 'admin' AND permissions = '[]' THEN 1 END) AS unassignedCount
                FROM account_users WHERE role = 'admin' OR permissions IS NOT NULL
            """).fetchone()
            page = clamp_page(page, counts["total"])
            users = db.execute("""
                SELECT id, username, role, permissions FROM account_users
                WHERE role = 'admin' OR permissions IS NOT NULL ORDER BY id DESC LIMIT ? OFFSET ?
            """, (PAGE_SIZE, (page - 1) * PAGE_SIZE))
            return {**counts, "page": page, "pageSize": PAGE_SIZE, "users": [_public_user(row) for row in users]}

    def update_permissions(self, user_id, permissions):
        if type(user_id) is not int or not 0 < user_id < 2**63:
            raise AccountError(400, "后台账号编号无效。")
        grants = _section_grants(permissions)
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT id, username, role, permissions FROM account_users WHERE id = ?",
                              (user_id,)).fetchone()
            if user and user["role"] == "admin":
                raise AccountError(403, "管理员拥有全部栏目权限。")
            if not user or user["permissions"] is None:
                raise AccountError(404, "后台账号不存在。")
            db.execute("UPDATE account_users SET permissions = ? WHERE id = ?", (json.dumps(grants), user_id))
            return {"id": user_id, "username": user["username"], "role": user["role"], "permissions": grants}

    def _begin_attempt(self, name_key):
        now = int(time.time())
        # Commit the reservation before hashing so simultaneous attempts count.
        with self._database() as db:
            db.execute("DELETE FROM account_login_limits WHERE expires_at <= ?", (now,))
            changed = db.execute("""
                INSERT INTO account_login_limits(name_key, attempts, expires_at) VALUES (?, 1, ?)
                ON CONFLICT(name_key) DO UPDATE SET attempts = attempts + 1 WHERE attempts < ?
            """, (name_key, now + LOGIN_WINDOW_SECONDS, MAX_LOGIN_ATTEMPTS))
            if not changed.rowcount:
                raise AccountError(429, "登录尝试过多，请在五分钟后重试。")
            return db.execute("SELECT * FROM account_users WHERE name_key = ?", (name_key,)).fetchone()

    def login(self, username, password):
        _, name_key, encoded = _credentials(username, password)
        with self._hash_slot():
            stored = self._begin_attempt(name_key)
            salt, rounds = (stored["salt"], stored["rounds"]) if stored else (self._dummy_salt, PASSWORD_ROUNDS)
            digest = hashlib.pbkdf2_hmac("sha256", encoded, salt, rounds)
            if stored is None or not hmac.compare_digest(stored["password_hash"], digest):
                raise AccountError(401, "用户名或密码不正确。")
        with self._database() as db:
            db.execute("DELETE FROM account_login_limits WHERE name_key = ?", (name_key,))
            return self._new_session(db, stored["id"])

    def resolve(self, raw_token):
        digest = _token_digest(raw_token)
        if digest is None:
            return None
        with self._database() as db:
            user = db.execute("""
                SELECT u.id, u.username, u.role, u.permissions FROM account_sessions s
                JOIN account_users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ?
            """, (digest, int(time.time()))).fetchone()
            return _public_user(user) if user else None

    def logout(self, raw_token):
        digest = _token_digest(raw_token)
        if digest is not None:
            with self._database() as db:
                db.execute("DELETE FROM account_sessions WHERE token_hash = ?", (digest,))
