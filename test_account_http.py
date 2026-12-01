import hashlib
import http.client
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from accounts import SESSION_SECONDS, AccountStore
from history_store import HistoryStore
from preview import MATTE_REQUESTS, SAM_REQUESTS, UPSCALE_SCALES
from test_history_store import QuietPreview, make_png


REQUEST_ID = "d37577e9-2c0d-4580-b8bc-ae2a7c77f029"


@contextmanager
def service(database):
    with ThreadingHTTPServer(("127.0.0.1", 0), QuietPreview) as server:
        server.history = HistoryStore(database)
        server.accounts = AccountStore(database)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join()


def request(address, method, path, *, cookie="", headers=None, body=None):
    connection = http.client.HTTPConnection(*address, timeout=5)
    try:
        outgoing = dict(headers or {})
        if cookie:
            outgoing["Cookie"] = cookie
        connection.request(method, path, body, outgoing)
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


class AccountHttpTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(directory) / "history.sqlite3"
        self.png = make_png((80, 120, 200, 90))

    def post_json(self, address, path, data, **kwargs):
        headers = {"Content-Type": "application/json", **kwargs.pop("headers", {})}
        return request(address, "POST", path, headers=headers, body=json.dumps(data).encode(), **kwargs)

    def authenticate(self, address, name, action="register"):
        status, headers, body = self.post_json(address, "/account/" + action,
                                               {"username": name, "password": "studio-password-123"})
        self.assertIn(status, (200, 201), body)
        cookies = SimpleCookie(headers["Set-Cookie"])
        self.assertEqual(len(cookies), 1)
        token = next(iter(cookies.values()))
        self.assertTrue(token["httponly"])
        self.assertIn(token["samesite"].lower(), {"strict", "lax"})
        cookie = token.key + "=" + token.value
        user = self.me(address, cookie)
        self.assertEqual(user["username"], name)
        self.assertGreater(user["id"], 0)
        return user["id"], cookie

    def me(self, address, cookie=""):
        status, _, body = request(address, "GET", "/account/me", cookie=cookie)
        self.assertEqual(status, 200, body)
        return json.loads(body)["user"]

    def save(self, address, name, cookie="", account_id=None):
        headers = {"Content-Type": "application/octet-stream"}
        if account_id is not None:
            headers["X-Account-Id"] = str(account_id)
        metadata = {"name": name, "mode": "自动抠图", "requestId": REQUEST_ID}
        body = json.dumps(metadata).encode() + b"\n" + self.png
        return request(address, "POST", "/history", headers=headers, cookie=cookie, body=body)

    def list_ids(self, address, cookie):
        status, _, body = request(address, "GET", "/history", cookie=cookie)
        self.assertEqual(status, 200, body)
        return [record["id"] for record in json.loads(body)]

    def test_private_records_survive_restart_and_logout_revokes_cookie(self):
        with service(self.database) as address:
            self.assertIsNone(self.me(address))
            account_id, cookie = self.authenticate(address, "测试用户")
            status, _, body = self.save(address, "private.png", cookie, account_id)
            self.assertEqual(status, 200, body)
            record_id = json.loads(body)["id"]

        with service(self.database) as address:
            self.assertEqual(self.me(address, cookie)["id"], account_id)
            self.assertEqual(self.list_ids(address, cookie), [record_id])
            self.assertIn(self.post_json(address, "/account/logout", {}, cookie=cookie)[0], (200, 204))
            self.assertIsNone(self.me(address, cookie))
            self.assertIsNone(self.me(address, cookie.split("=")[0] + "=invalid"))
            status, _, _ = self.save(address, "late.png", cookie, account_id)
            self.assertEqual(status, 401)
            self.assertEqual(request(address, "GET", "/history")[0], 401)
            self.assertEqual(self.post_json(address, "/account/login",
                             {"username": "测试用户", "password": "wrong-password"})[0], 401)
            logged_in_id, new_cookie = self.authenticate(address, "测试用户", action="login")
            self.assertEqual(logged_in_id, account_id)
            self.assertNotEqual(new_cookie, cookie)
            self.assertEqual(self.list_ids(address, new_cookie), [record_id])

    def test_accounts_have_isolated_history_even_with_reused_request_id(self):
        with service(self.database) as address:
            alice, alice_cookie = self.authenticate(address, "alice")
            bob, bob_cookie = self.authenticate(address, "bob")
            workspaces = [(alice, alice_cookie), (bob, bob_cookie)]
            records = []
            for account, cookie in workspaces:
                status, _, body = self.save(address, "same.png", cookie, account)
                self.assertEqual(status, 200, body)
                records.append(json.loads(body)["id"])
            self.assertEqual(len(set(records)), 2)
            for (account, cookie), own_record in zip(workspaces, records):
                self.assertEqual(self.list_ids(address, cookie), [own_record])
                for other_record in set(records) - {own_record}:
                    path = f"/history/{other_record}"
                    self.assertEqual(request(address, "GET", path + "/image", cookie=cookie)[0], 404)
                    headers = {"X-Account-Id": str(account)}
                    self.assertIn(request(address, "DELETE", path, cookie=cookie, headers=headers)[0], (204, 404))
            for (account, cookie), own_record in zip(workspaces, records):
                self.assertEqual(request(address, "GET", f"/history/{own_record}/image", cookie=cookie)[2], self.png)
            for claimed_id in (None, bob):
                # A queued save or deletion from an old tab must not affect the new account.
                self.assertEqual(self.save(address, "late.png", alice_cookie, claimed_id)[0], 409)
                headers = {} if claimed_id is None else {"X-Account-Id": str(claimed_id)}
                self.assertEqual(request(address, "DELETE", f"/history/{records[0]}",
                                         headers=headers, cookie=alice_cookie)[0], 409)
            self.assertEqual(self.list_ids(address, alice_cookie), [records[0]])

    def test_workbench_endpoints_require_a_valid_session(self):
        processing_routes = [
            "/cutout", "/cutout/guided", "/cutout/portrait", "/cutout/auto", "/cutout/manual",
            "/cutout/emission", *MATTE_REQUESTS, *SAM_REQUESTS, *UPSCALE_SCALES,
        ]
        with service(self.database) as address:
            account_id, cookie = self.authenticate(address, "editor")
            status, _, body = self.save(address, "original.png", cookie, account_id)
            self.assertEqual(status, 200, body)
            record_id = json.loads(body)["id"]
            requests = [
                ("GET", "/config"), ("GET", "/upscale/progress/" + "a" * 32), ("GET", "/history"),
                ("GET", f"/history/{record_id}/image"), ("DELETE", f"/history/{record_id}"),
                ("POST", "/history"), *(("POST", path) for path in processing_routes),
            ]
            future = time.time() + SESSION_SECONDS + 1
            with patch("accounts.time.time", return_value=future):
                for session, current_cookie in [("signed out", ""), ("expired", cookie)]:
                    self.assertIsNone(self.me(address, current_cookie))
                    for method, route in requests:
                        with self.subTest(session=session, method=method, route=route):
                            status, _, _ = request(address, method, route, cookie=current_cookie,
                                                   headers={"X-Account-Id": str(account_id)})
                            self.assertEqual(status, 401)
            _, new_cookie = self.authenticate(address, "editor", action="login")
            self.assertEqual(self.list_ids(address, new_cookie), [record_id])

    def test_pre_account_records_and_receipts_stay_on_disk_and_unassigned(self):
        # The previous history schema had a global idempotency key and no account column.
        deleted_metadata = json.dumps({"kind": "cutout", "mode": "自动抠图", "name": "removed.png"},
                                      sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(json.dumps([deleted_metadata, None, None]).encode() + self.png).digest()
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("""CREATE TABLE history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, save_key TEXT UNIQUE,
                digest BLOB, created_at INTEGER, metadata TEXT, png BLOB)""")
            record_id = database.execute("""INSERT INTO history (created_at, metadata, png)
                                           VALUES (?, ?, ?)""",
                                         (1700000000000, '{"name":"before.png","kind":"cutout"}',
                                          self.png)).lastrowid
            receipt_id = database.execute("INSERT INTO history (save_key, digest) VALUES (?, ?)",
                                          (REQUEST_ID, digest)).lastrowid
        with service(self.database) as address:
            status, _, body = self.save(address, "removed.png")
            self.assertEqual(status, 401, body)
            self.assertEqual(request(address, "GET", "/history")[0], 401)
            self.assertEqual(request(address, "GET", f"/history/{record_id}/image")[0], 401)
            account, cookie = self.authenticate(address, "first-user")
            self.assertEqual(self.list_ids(address, cookie), [])
            self.assertEqual(request(address, "GET", f"/history/{record_id}/image", cookie=cookie)[0], 404)
            status, _, body = self.save(address, "removed.png", cookie, account)
            self.assertEqual(status, 200, body)
            new_id = json.loads(body)["id"]
            self.assertNotEqual(new_id, receipt_id)
            self.assertEqual(self.list_ids(address, cookie), [new_id])
        store = HistoryStore(self.database)
        self.assertEqual([row["id"] for row in store.list(owner_id=0)], [record_id])
        with store.open_image(record_id, owner_id=0) as image:
            self.assertEqual(image.read(), self.png)
        with closing(sqlite3.connect(self.database)) as database:
            receipt = database.execute("""SELECT owner_id, digest, metadata FROM workspace_history
                                        WHERE id = ?""", (receipt_id,)).fetchone()
            self.assertEqual(receipt, (0, digest, None))

    def test_cross_origin_account_requests_cannot_start_or_end_a_session(self):
        with service(self.database) as address:
            credentials = {"username": "artist", "password": "studio-password-123"}
            foreign = {"Origin": "https://other.example"}
            self.assertEqual(self.post_json(address, "/account/register", credentials, headers=foreign)[0], 403)
            account_id, cookie = self.authenticate(address, credentials["username"])
            self.assertEqual(self.post_json(address, "/account/login", credentials, headers=foreign)[0], 403)
            self.assertEqual(self.post_json(address, "/account/logout", {}, cookie=cookie, headers=foreign)[0], 403)
            self.assertEqual(self.me(address, cookie)["id"], account_id)


if __name__ == "__main__":
    unittest.main()
