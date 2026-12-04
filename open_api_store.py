"""Persistent Open API access settings and revocable integration credentials."""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from pagination import PAGE_SIZE, clamp_page


_API_KEY = re.compile(r"cos_[A-Za-z0-9_-]{43}")
SCOPES = ("cutout", "upscale", "stamp")


class OpenApiStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._database() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS open_api_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER NOT NULL DEFAULT 0
                );
                INSERT OR IGNORE INTO open_api_settings (id) VALUES (1);
                CREATE TABLE IF NOT EXISTS open_api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner INTEGER NOT NULL REFERENCES account_users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    scopes TEXT NOT NULL,
                    prefix TEXT NOT NULL,
                    key_hash BLOB NOT NULL UNIQUE,
                    created_at INTEGER NOT NULL
                );
            """)

    @contextmanager
    def _database(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    def settings(self):
        with self._database() as db:
            row = db.execute("SELECT enabled FROM open_api_settings WHERE id = 1").fetchone()
        return {"enabled": bool(row["enabled"])}

    def configure(self, payload):
        if not isinstance(payload, dict) or payload.keys() != {"enabled"} or type(payload["enabled"]) is not bool:
            raise ValueError("请提供有效的开放 API 开关。")
        enabled = payload["enabled"]
        with self._database() as db:
            db.execute("UPDATE open_api_settings SET enabled = ? WHERE id = 1", (enabled,))
        return {"enabled": enabled}

    def keys(self, page=1):
        with self._database() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM open_api_keys").fetchone()[0]
            page = clamp_page(page, total)
            rows = db.execute("""
                SELECT id, name, scopes, prefix, created_at AS createdAt FROM open_api_keys ORDER BY id DESC
                LIMIT ? OFFSET ?
            """, (PAGE_SIZE, (page - 1) * PAGE_SIZE))
            keys = [dict(row, scopes=json.loads(row["scopes"])) for row in rows]
            return {"keys": keys, "page": page, "pageSize": PAGE_SIZE, "total": total}

    def create_key(self, name, owner, scopes):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64 or not name.strip().isprintable():
            raise ValueError("请输入 1 至 64 个字符的密钥名称。")
        if type(owner) is not int or not 1 <= owner <= 2**63 - 1:
            raise ValueError("请选择有效的账号。")
        if (not isinstance(scopes, list) or not 1 <= len(scopes) <= len(SCOPES)
                or any(scope not in SCOPES for scope in scopes) or len(set(scopes)) != len(scopes)):
            raise ValueError("请选择密钥可以调用的功能。")
        name = name.strip()
        secret = "cos_" + secrets.token_urlsafe(32)
        prefix = secret[:12]
        created = int(time.time())
        with self._database() as db:
            cursor = db.execute("""
                INSERT INTO open_api_keys (owner, name, scopes, prefix, key_hash, created_at)
                SELECT id, ?, ?, ?, ?, ? FROM account_users WHERE id = ?
            """, (name, json.dumps(scopes), prefix, hashlib.sha256(secret.encode("ascii")).digest(), created, owner))
            if not cursor.rowcount:
                raise ValueError("找不到密钥所属的账号。")
            key_id = cursor.lastrowid
        return {"id": key_id, "name": name, "scopes": scopes, "prefix": prefix, "createdAt": created, "key": secret}

    def revoke_key(self, key_id):
        if type(key_id) is not int or not 1 <= key_id <= 2**63 - 1:
            raise ValueError("密钥编号无效。")
        with self._database() as db:
            return bool(db.execute("DELETE FROM open_api_keys WHERE id = ?", (key_id,)).rowcount)

    def authenticate(self, secret):
        if not isinstance(secret, str) or not _API_KEY.fullmatch(secret):
            return None
        digest = hashlib.sha256(secret.encode("ascii")).digest()
        with self._database() as db:
            row = db.execute("""
                SELECT k.owner, k.scopes FROM open_api_keys k
                JOIN account_users u ON u.id = k.owner
                CROSS JOIN open_api_settings s
                WHERE k.key_hash = ? AND s.id = 1 AND s.enabled = 1
            """, (digest,)).fetchone()
            return {"owner": row["owner"], "scopes": json.loads(row["scopes"])} if row else None
