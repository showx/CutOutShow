"""Persistent workbench results scoped to individual accounts."""

import hashlib
import json
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryFile
from uuid import UUID

from PIL import Image

from pagination import PAGE_SIZE, clamp_page


MAX_METADATA_BYTES = 16 << 10
# A 36-megapixel RGBA result may exceed the 32 MiB source upload limit.
MAX_PNG_BYTES = 160 << 20
CHUNK_SIZE = 256 << 10
# Early cutout records have no kind field.
KIND_PREDICATES = {kind: f"COALESCE(json_extract(metadata, '$.kind'), 'cutout') = '{kind}'"
                   for kind in ("cutout", "upscale", "stamp")}


class HistoryConflict(ValueError):
    pass


def _metadata(fields):
    if not isinstance(fields, dict):
        raise ValueError("历史信息格式无效")
    if not isinstance(fields.get("name"), str) or not fields["name"].strip():
        raise ValueError("缺少图片名称")
    record = {"kind": fields.get("kind", "cutout")}
    if record["kind"] not in ("cutout", "upscale"):
        raise ValueError("历史记录类型无效")
    for key in ("name", "mode", "model", "duration", "downloadName"):
        if key in fields:
            if not isinstance(fields[key], str):
                raise ValueError("历史记录文字字段无效")
            record[key] = fields[key]
    for key in ("width", "height", "outputWidth", "outputHeight", "scale"):
        if key in fields:
            if type(fields[key]) is not int or not 0 < fields[key] <= 2**31 - 1:
                raise ValueError("图片尺寸或倍率无效")
            record[key] = fields[key]
    if "batch" in fields:
        if type(fields["batch"]) is not bool:
            raise ValueError("批量处理标记无效")
        record["batch"] = fields["batch"]
    return record


class HistoryStore:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            # Older workbenches read every row in 'history'. Keep private rows out of their reach.
            if "workspace_history" not in tables and "history" in tables:
                db.execute("ALTER TABLE history RENAME TO workspace_history")
                columns = db.execute("PRAGMA table_info(workspace_history)")
                if "owner_id" not in {row[1] for row in columns}:
                    db.execute("ALTER TABLE workspace_history ADD COLUMN owner_id INTEGER NOT NULL DEFAULT 0")
            db.execute("""
                CREATE TABLE IF NOT EXISTS workspace_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id INTEGER NOT NULL,
                    save_key TEXT UNIQUE,
                    digest BLOB,
                    created_at INTEGER,
                    metadata TEXT,
                    png BLOB,
                    content_type TEXT NOT NULL DEFAULT 'image/png'
                )
            """)
            if "content_type" not in {row[1] for row in db.execute("PRAGMA table_info(workspace_history)")}:
                db.execute("ALTER TABLE workspace_history ADD COLUMN content_type TEXT NOT NULL DEFAULT 'image/png'")
            db.execute("""CREATE INDEX IF NOT EXISTS history_by_owner_date
                          ON workspace_history(owner_id, created_at DESC, id DESC) WHERE metadata IS NOT NULL""")
            db.execute("""CREATE INDEX IF NOT EXISTS history_by_date
                          ON workspace_history(created_at DESC, id DESC, owner_id)
                          WHERE owner_id > 0 AND metadata IS NOT NULL""")
            # Index ordinary columns so incremental BLOB writes remain supported by SQLite.
            for kind, kind_predicate in KIND_PREDICATES.items():
                predicate = f"metadata IS NOT NULL AND {kind_predicate}"
                db.execute(f"""CREATE INDEX IF NOT EXISTS history_{kind}_by_owner_date
                               ON workspace_history(owner_id, created_at DESC, id DESC) WHERE {predicate}""")
                db.execute(f"""CREATE INDEX IF NOT EXISTS history_{kind}_by_date
                               ON workspace_history(created_at DESC, id DESC, owner_id)
                               WHERE owner_id > 0 AND {predicate}""")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def save_stamp(self, owner_id, record, content):
        """Archive the exact output of a successful server-side export."""
        created = time.time_ns() // 1_000_000
        with closing(self._connect()) as db, db:
            row_id = db.execute("""INSERT INTO workspace_history (owner_id, created_at, metadata, content_type, png)
                                   VALUES (?, ?, ?, ?, zeroblob(?))""",
                                (owner_id, created, json.dumps(record), record["contentType"], len(content))).lastrowid
            with db.blobopen("workspace_history", "png", row_id) as blob:
                blob.write(content)

    def list(self, owner_id, *, all_accounts=False):
        return self.list_page(owner_id, all_accounts=all_accounts)["items"]

    def list_page(self, owner_id, *, page=1, kind="all", all_accounts=False):
        if kind != "all" and kind not in KIND_PREDICATES:
            raise ValueError("历史记录类型无效")
        source = "FROM workspace_history h "
        if all_accounts:
            source += "JOIN account_users u ON u.id = h.owner_id WHERE h.owner_id > 0"
            params = []
            username_column = "u.username"
        else:
            source += "WHERE h.owner_id = ?"
            params = [owner_id]
            username_column = "NULL"
        source += " AND h.metadata IS NOT NULL"
        if kind != "all":
            source += " AND " + KIND_PREDICATES[kind]
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            total = db.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
            page = clamp_page(page, total)
            rows = db.execute(f"""SELECT h.id, h.created_at, h.metadata, h.owner_id, {username_column}
                                  {source} ORDER BY h.created_at DESC, h.id DESC LIMIT ? OFFSET ?""",
                              [*params, PAGE_SIZE, (page - 1) * PAGE_SIZE])
            records = []
            for row_id, created, metadata, account_id, username in rows:
                record = dict(json.loads(metadata), id=row_id, createdAt=created, ownerId=account_id)
                if username is not None:
                    record["ownerName"] = username
                records.append(record)
            return {"items": records, "page": page, "pageSize": PAGE_SIZE, "total": total}

    @contextmanager
    def open_result(self, row_id, owner_id, *, stamp, all_accounts=False):
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            if all_accounts:
                row = db.execute("""
                    SELECT h.metadata, h.content_type FROM workspace_history h
                    JOIN account_users u ON u.id = h.owner_id
                    WHERE h.id=? AND h.owner_id > 0 AND h.metadata IS NOT NULL
                """, (row_id,)).fetchone()
            else:
                row = db.execute("""SELECT metadata, content_type FROM workspace_history
                                    WHERE id=? AND owner_id=? AND metadata IS NOT NULL""",
                                 (row_id, owner_id)).fetchone()
            if row is None or (json.loads(row[0]).get("kind") == "stamp") != stamp:
                yield None
                return
            with db.blobopen("workspace_history", "png", row_id, readonly=True) as blob:
                yield row[1], blob

    @contextmanager
    def open_image(self, row_id, owner_id):
        with self.open_result(row_id, owner_id, stamp=False) as result:
            yield result[1] if result is not None else None

    def remove(self, row_id, owner_id):
        with closing(self._connect()) as db, db:
            # Retain only an idempotency receipt. A stale importer must not restore a deleted image.
            db.execute("DELETE FROM workspace_history WHERE id=? AND owner_id=? AND save_key IS NULL", (row_id, owner_id))
            db.execute("UPDATE workspace_history SET png=NULL, metadata=NULL, created_at=NULL WHERE id=? AND owner_id=?",
                       (row_id, owner_id))

    def save(self, fields, stream, size, owner_id):
        record = _metadata(fields)
        created = fields.get("createdAt")
        if "createdAt" in fields and (type(created) is not int or not 0 <= created <= 8_640_000_000_000_000):
            raise ValueError("历史记录时间无效")
        legacy_id = fields.get("legacyId")
        if "legacyId" in fields and (type(legacy_id) is not int or not 0 < legacy_id <= 2**53 - 1 or created is None):
            raise ValueError("旧版历史记录缺少有效的编号或时间")
        save_key = None
        if "requestId" in fields:
            try:
                save_key = str(UUID(str(fields["requestId"])))
            except ValueError as exc:
                raise ValueError("历史记录请求编号无效") from exc
        if not 0 < size <= MAX_PNG_BYTES:
            raise ValueError("历史图片为空或过大")
        metadata = json.dumps(record, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(json.dumps([metadata, created, legacy_id]).encode("ascii"))
        with TemporaryFile() as png:
            remaining = size
            while remaining:
                chunk = stream.read(min(remaining, CHUNK_SIZE))
                if not chunk:
                    raise ValueError("历史图片未接收完整")
                png.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
            png.seek(0)
            try:
                with Image.open(png, formats=("PNG",)) as image:
                    image.verify()
            except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
                raise ValueError("无效的历史 PNG 图片") from exc
            if legacy_id is not None:
                save_key = "legacy-" + digest.hexdigest()
            if save_key:
                save_key = f"{owner_id}/{save_key}"
            created = time.time_ns() // 1_000_000 if created is None else created
            png.seek(0)
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if save_key:
                    prior = db.execute("SELECT id, digest, created_at FROM workspace_history WHERE owner_id=? AND save_key=?",
                                       (owner_id, save_key)).fetchone()
                    if prior:
                        row_id, old_digest, old_date = prior
                        if old_digest != digest.digest():
                            raise HistoryConflict("历史记录请求编号已用于其他图片")
                        if old_date is None:
                            return {"id": row_id, "deleted": True}
                        return dict(record, id=row_id, createdAt=old_date)
                row_id = db.execute("""INSERT INTO workspace_history (owner_id, save_key, digest, created_at, metadata, png)
                                       VALUES (?, ?, ?, ?, ?, zeroblob(?))""",
                                    (owner_id, save_key, digest.digest(), created, metadata, size)).lastrowid
                with db.blobopen("workspace_history", "png", row_id) as blob:
                    shutil.copyfileobj(png, blob, CHUNK_SIZE)
        return dict(record, id=row_id, createdAt=created)
