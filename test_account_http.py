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
from urllib.parse import urlencode

from accounts import SECTION_LABELS, SESSION_SECONDS, AccountStore
from history_store import HistoryStore
from open_api_store import OpenApiStore
from preview import MATTE_REQUESTS, SAM_REQUESTS, UPSCALE_SCALES
from preview_queue import JobQueue
from stamp_workspace import DOCX_MIME, StampPages
from test_history_store import QuietPreview, make_png


REQUEST_ID = "d37577e9-2c0d-4580-b8bc-ae2a7c77f029"


@contextmanager
def service(database):
    with ThreadingHTTPServer(("127.0.0.1", 0), QuietPreview) as server:
        server.history = HistoryStore(database)
        server.accounts = AccountStore(database)
        server.open_api = OpenApiStore(database)
        server.job_queue = JobQueue(min_free_mb=0)
        server.stamp_pages = StampPages()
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
    @patch.dict("os.environ", CUTOUT_PUBLIC_ORIGIN="https://studio.example")
    def test_https_proxy_origin(self):
        with service(self.database) as address:
            headers = {"Host": "studio.example", "Origin": "https://studio.example"}
            for overrides, expected in [({}, 200), ({"Origin": "https://other.example"}, 403),
                                        ({"Host": "other.example"}, 403), ({"Sec-Fetch-Site": "cross-site"}, 403)]:
                with self.subTest(overrides=overrides):
                    self.assertEqual(request(address, "GET", "/account/me", headers=headers | overrides)[0], expected)

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(directory) / "history.sqlite3"
        self.png = make_png((80, 120, 200, 90))

    def post_json(self, address, path, data, **kwargs):
        headers = {"Content-Type": "application/json", **kwargs.pop("headers", {})}
        return request(address, "POST", path, headers=headers, body=json.dumps(data).encode(), **kwargs)

    def create_and_login(self, address, name):
        AccountStore(self.database).create_user(name, "studio-password-123", list(SECTION_LABELS))
        return self.login(address, name)

    def login(self, address, name):
        status, headers, body = self.post_json(address, "/account/login",
                                               {"username": name, "password": "studio-password-123"})
        self.assertEqual(status, 200, body)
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
            account_id, cookie = self.create_and_login(address, "测试用户")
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
            logged_in_id, new_cookie = self.login(address, "测试用户")
            self.assertEqual(logged_in_id, account_id)
            self.assertNotEqual(new_cookie, cookie)
            self.assertEqual(self.list_ids(address, new_cookie), [record_id])

    def test_accounts_have_isolated_history_even_with_reused_request_id(self):
        with service(self.database) as address:
            alice, alice_cookie = self.create_and_login(address, "alice")
            bob, bob_cookie = self.create_and_login(address, "bob")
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
            "/api/stamp/preview?company=Example", "/api/stamp/document?company=Example",
            "/api/stamp/pages", "/api/stamp/uyghur-draft?company=Example",
        ]
        with service(self.database) as address:
            account_id, cookie = self.create_and_login(address, "editor")
            status, _, body = self.save(address, "original.png", cookie, account_id)
            self.assertEqual(status, 200, body)
            record_id = json.loads(body)["id"]
            requests = [
                ("GET", "/api/stamp/styles"),
                ("GET", "/config"), ("GET", "/upscale/progress/" + "a" * 32), ("GET", "/history"),
                ("GET", f"/history/{record_id}/image"), ("GET", f"/history/{record_id}/file"),
                ("DELETE", f"/history/{record_id}"),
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
            _, new_cookie = self.login(address, "editor")
            self.assertEqual(self.list_ids(address, new_cookie), [record_id])

    def test_admin_can_read_account_history_but_only_delete_own_results(self):
        with service(self.database) as address:
            AccountStore(self.database).create_first_admin("owner", "studio-password-123")
            admin_id, admin_cookie = self.login(address, "owner")
            user_id, user_cookie = self.create_and_login(address, "alice")
            for cookie, account in ((admin_cookie, admin_id), (user_cookie, user_id)):
                self.assertEqual(self.save(address, "same.png", cookie, account)[0], 200)

            status, _, body = request(address, "GET", "/history", cookie=admin_cookie)
            self.assertEqual(status, 200, body)
            records = {row["ownerId"]: row for row in json.loads(body)}
            self.assertEqual({k: v["ownerName"] for k, v in records.items()}, {admin_id: "owner", user_id: "alice"})
            user_record = records[user_id]["id"]
            admin_record = records[admin_id]["id"]
            self.assertEqual(self.list_ids(address, user_cookie), [user_record])
            path = f"/history/{user_record}"
            self.assertEqual(request(address, "GET", path + "/image", cookie=admin_cookie)[2], self.png)
            self.assertEqual(request(address, "GET", path + "/file", cookie=admin_cookie)[0], 404)
            self.assertEqual(request(address, "GET", f"/history/{admin_record}/image", cookie=user_cookie)[0], 404)
            self.assertEqual(request(address, "GET", "/history", cookie=user_cookie,
                                     headers={"X-Account-Id": str(admin_id)})[0], 409)

            headers = {"X-Account-Id": str(admin_id)}
            request(address, "DELETE", path, cookie=admin_cookie, headers=headers)
            self.assertEqual(self.list_ids(address, user_cookie), [user_record])
            self.assertEqual(request(address, "DELETE", f"/history/{admin_record}",
                                     cookie=admin_cookie, headers=headers)[0], 204)
            self.assertEqual(self.list_ids(address, admin_cookie), [user_record])

    def test_stamp_uyghur_draft_uses_one_company_name_and_no_document(self):
        route = "/api/stamp/uyghur-draft"
        with service(self.database) as address:
            _, cookie = self.create_and_login(address, "stamp-drafter")
            for company in ("霍尔果斯示例商贸有限公司", "我是一个测试仔"):
                with self.subTest(company=company):
                    query = urlencode({"company": company})
                    status, headers, body = request(address, "POST", route + "?" + query, cookie=cookie)
                    self.assertEqual(status, 200, body)
                    self.assertEqual(headers.get_content_type(), "application/json")
                    result = json.loads(body)
                    self.assertEqual(set(result), {"uyghur"})
                    self.assertRegex(result["uyghur"], r"^[\u0600-\u06ff]+(?: [\u0600-\u06ff]+)*$")
                    self.assertLessEqual(len(result["uyghur"]), 96)

            query = urlencode({"company": "霍尔果斯示例商贸有限公司"})
            for bad_query, upload in (
                ("", None), ("company=", None), ("company=x", None), ("company=" + "x" * 49, None),
                (query + "&" + query, None), (query + "&serial=100", None), (query, b"unexpected"),
            ):
                with self.subTest(query=bad_query, upload=upload):
                    status, _, _ = request(address, "POST", route + "?" + bad_query, cookie=cookie, body=upload)
                    self.assertEqual(status, 400)

    def test_stamp_style_catalog_and_preview_share_selection(self):
        styles = [{"id": "auto", "label": "通用圆章"}, {"id": "horgos", "label": "霍尔果斯双语圆章"},
                  {"id": "alternate", "label": "斑驳圆章"}]
        fonts = [{"id": "template", "label": "模板宋体"}, {"id": "sans", "label": "黑体"}]
        effects = [{"id": "template", "label": "跟随章面"}, {"id": "grain", "label": "颗粒"}]
        with service(self.database) as address:
            _, cookie = self.create_and_login(address, "stamp-editor")
            with (patch("seal_renderer.list_seal_styles", return_value=styles),
                  patch("seal_fonts.list_seal_fonts", return_value=fonts),
                  patch("seal_renderer.list_text_effects", return_value=effects)):
                status, _, body = request(address, "GET", "/api/stamp/styles", cookie=cookie)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), {"default": "auto", "styles": styles,
                                                    "fonts": fonts, "effects": effects})
            query = urlencode(dict(company="自定义公司", style="horgos", uyghur="قورغاس", serial="000123",
                                   font="sans", effect="grain"))
            with patch("seal_renderer.render_seal", return_value=self.png) as render:
                status, headers, body = request(address, "POST", "/api/stamp/preview?" + query, cookie=cookie)
                self.assertEqual((status, headers.get_content_type(), body), (200, "image/png", self.png))
                render.assert_called_once_with("自定义公司", "horgos", uyghur="قورغاس", serial="000123",
                                               font="sans", effect="grain")

    def test_stamp_exports_archive_returned_file_and_survive_restart(self):
        # Both the old raw .docx and multi-mark payload must be archived, with
        # the extension determined by the actual single-page or ZIP result.
        name = "报价单.v2.DOCX"
        with service(self.database) as address:
            owner, cookie = self.create_and_login(address, "文档编辑")
            other, other_cookie = self.create_and_login(address, "其他用户")
            row_ids = []
            for fmt, mime in (("docx", DOCX_MIME), ("pdf", "application/pdf"), ("png", "image/png"),
                              ("jpg", "image/jpeg"), ("jpg", "application/zip")):
                manual = mime == "application/zip"
                if manual:
                    marks = [{"company": company, "page": page, "x": .4, "y": .5}
                             for page, company in enumerate(("测试公司", "合作公司"), 1)]
                    data = json.dumps({"stamps": marks}).encode() + b"\nsource-file"
                    fields = {"name": name, "format": fmt}
                    content_type = "application/octet-stream"
                else:
                    data = b"source-file"
                    fields = {"company": "测试公司", "name": name, "format": fmt}
                    content_type = DOCX_MIME
                route = "/api/stamp/document?" + urlencode(fields)
                result = b"exported-" + mime.encode()
                with patch.object(StampPages, "export", return_value=(result, mime)) as export:
                    headers = {"Content-Type": content_type, "X-Account-Id": str(other)}
                    self.assertEqual(request(address, "POST", route, cookie=cookie, headers=headers, body=data)[0], 409)
                    export.assert_not_called()
                    headers["X-Account-Id"] = str(owner)
                    status, returned_headers, body = request(address, "POST", route, cookie=cookie,
                                                              headers=headers, body=data)
                    self.assertEqual((status, returned_headers.get_content_type(), body), (200, mime, result))
                _, _, listing = request(address, "GET", "/history", cookie=cookie)
                record = json.loads(listing)[0]
                self.assertEqual((record["kind"], record["name"]), ("stamp", name))
                self.assertEqual(record["company"], "测试公司、合作公司" if manual else "测试公司")
                self.assertEqual((record["format"], record["contentType"]), (fmt, mime))
                self.assertEqual(record["mode"], "手动定位" if manual else "自动定位")
                self.assertEqual(record["stampCount"], 2 if manual else 1)
                self.assertEqual(record["downloadName"], "报价单.v2-已盖章." + ("zip" if manual else fmt))
                row_ids.append((record["id"], mime, result))
            with patch.object(StampPages, "export", side_effect=ValueError("找不到落款")):
                self.assertEqual(request(address, "POST", route, cookie=cookie, headers=headers, body=data)[0], 400)
            with (patch.object(StampPages, "export", return_value=(b"archive", "application/zip")),
                  patch.object(HistoryStore, "save_stamp", side_effect=sqlite3.OperationalError("disk full"))):
                self.assertEqual(request(address, "POST", route, cookie=cookie, headers=headers, body=data)[0], 503)
        with service(self.database) as address:
            self.assertEqual(self.list_ids(address, cookie), [row_id for row_id, _, _ in reversed(row_ids)])
            self.assertEqual(self.list_ids(address, other_cookie), [])
            for row_id, mime, result in row_ids:
                path = f"/history/{row_id}"
                status, headers, body = request(address, "GET", path + "/file", cookie=cookie)
                self.assertEqual((status, headers.get_content_type(), body), (200, mime, result))
                self.assertEqual(request(address, "GET", path + "/image", cookie=cookie)[0], 404)
                self.assertEqual(request(address, "GET", path + "/file", cookie=other_cookie)[0], 404)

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
            account, cookie = self.create_and_login(address, "first-user")
            self.assertEqual(self.list_ids(address, cookie), [])
            self.assertEqual(request(address, "GET", f"/history/{record_id}/image", cookie=cookie)[0], 404)
            status, _, body = self.save(address, "removed.png", cookie, account)
            self.assertEqual(status, 200, body)
            new_id = json.loads(body)["id"]
            self.assertNotEqual(new_id, receipt_id)
            self.assertEqual(self.list_ids(address, cookie), [new_id])
            AccountStore(self.database).create_first_admin("owner", "studio-password-123")
            _, admin_cookie = self.login(address, "owner")
            self.assertEqual(self.list_ids(address, admin_cookie), [new_id])
            self.assertEqual(request(address, "GET", f"/history/{record_id}/image", cookie=admin_cookie)[0], 404)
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
            account_id, cookie = self.create_and_login(address, credentials["username"])
            self.assertEqual(self.post_json(address, "/account/login", credentials, headers=foreign)[0], 403)
            self.assertEqual(self.post_json(address, "/account/logout", {}, cookie=cookie, headers=foreign)[0], 403)
            self.assertEqual(self.me(address, cookie)["id"], account_id)

    def test_admin_page_requires_administrator_session(self):
        with service(self.database) as address:
            status, headers, _ = request(address, "GET", "/admin")
            self.assertEqual(status, 302)
            self.assertEqual(headers["Location"], "/")
            _, user_cookie = self.create_and_login(address, "designer")
            self.assertEqual(request(address, "GET", "/admin", cookie=user_cookie)[0], 403)

            AccountStore(self.database).create_first_admin("owner", "studio-password-123")
            _, admin_cookie = self.login(address, "owner")
            for path in ("/admin", "/admin/"):
                status, headers, page = request(address, "GET", path, cookie=admin_cookie)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get_content_type(), "text/html")
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertIn(b"/admin.js", page)
                self.assertIn(b"/admin.css", page)

    def test_only_admin_can_list_and_create_accounts(self):
        manage = "/admin/accounts"
        credentials = {"username": "designer", "password": "studio-password-123"}
        with service(self.database) as address:
            self.assertEqual(self.post_json(address, "/account/register", credentials)[0], 403)
            self.assertEqual(self.post_json(address, manage, credentials)[0], 401)
            self.assertEqual(request(address, "GET", manage)[0], 401)
            self.assertEqual(self.post_json(address, "/account/login", credentials)[0], 401)

            admin = AccountStore(self.database).create_first_admin("owner", "studio-password-123")
            _, admin_cookie = self.login(address, "owner")
            self.assertEqual(self.post_json(address, manage, credentials, cookie=admin_cookie,
                                           headers={"Origin": "https://other.example"})[0], 403)
            self.assertEqual(self.post_json(address, manage, {**credentials, "role": "admin"},
                                           cookie=admin_cookie)[0], 400)
            status, headers, body = self.post_json(address, manage, credentials, cookie=admin_cookie)
            self.assertEqual(status, 201, body)
            self.assertIsNone(headers["Set-Cookie"])
            created = json.loads(body)["user"]
            self.assertEqual(created, {"id": created["id"], "username": "designer", "role": "user", "permissions": []})
            self.assertEqual(self.me(address, admin_cookie), admin)
            self.assertEqual(self.post_json(address, manage, credentials, cookie=admin_cookie)[0], 409)
            status, _, body = request(address, "GET", manage, cookie=admin_cookie)
            self.assertEqual(status, 200)
            self.assertCountEqual(json.loads(body)["users"], [admin, created])

            _, user_cookie = self.login(address, "designer")
            self.assertEqual(self.me(address, user_cookie), created)
            new_credentials = {"username": "another-user", "password": credentials["password"]}
            self.assertEqual(request(address, "GET", manage, cookie=user_cookie)[0], 403)
            self.assertEqual(self.post_json(address, manage, new_credentials, cookie=user_cookie)[0], 403)
            self.assertEqual(self.post_json(address, "/account/login", new_credentials)[0], 401)

    @patch("accounts.PASSWORD_ROUNDS", 1000)
    def test_admin_account_pages_include_global_counts_and_only_managed_users(self):
        path = "/admin/accounts"
        with service(self.database) as address:
            store = AccountStore(self.database)
            admin = store.create_first_admin("owner", "studio-password-123")
            _, cookie = self.login(address, "owner")
            for index in range(21):
                store.create_user(f"staff{index}", "studio-password-123", ["history"] if index else [])
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("UPDATE account_users SET permissions=NULL WHERE username='staff20'")
            _, _, body = request(address, "GET", path, cookie=cookie)
            first = json.loads(body)
            self.assertEqual((first["page"], first["pageSize"], first["total"]), (1, 20, 21))
            self.assertEqual((first["managerCount"], first["unassignedCount"]), (1, 1))
            self.assertEqual(len(first["users"]), 20)
            self.assertEqual(first["users"][0]["username"], "staff19")
            status, _, body = request(address, "GET", path + "?page=99", cookie=cookie)
            self.assertEqual(status, 200)
            last = json.loads(body)
            self.assertEqual((last["page"], last["users"]), (2, [admin]))
            self.assertEqual(request(address, "GET", path + "?page=0", cookie=cookie)[0], 400)
            self.assertEqual(request(address, "GET", path + "?page=2")[0], 401)

    def test_backend_account_grants_are_independent_and_apply_to_active_sessions(self):
        manage = "/admin/accounts"
        grants = manage + "/permissions"
        with service(self.database) as address:
            store = AccountStore(self.database)
            admin = store.create_first_admin("owner", "studio-password-123")
            _, admin_cookie = self.login(address, "owner")
            credentials = {"username": "operator", "password": "studio-password-123", "permissions": ["batch"]}
            status, _, body = self.post_json(address, manage, credentials, cookie=admin_cookie)
            self.assertEqual(status, 201, body)
            self.assertEqual(json.loads(body)["user"]["permissions"], ["batch"])
            operator, cookie = self.login(address, "operator")
            change = {"id": operator, "permissions": ["single", "history"]}
            self.assertEqual(self.post_json(address, grants, change)[0], 401)
            self.assertEqual(self.post_json(address, grants, change, cookie=cookie)[0], 403)
            self.assertEqual(self.post_json(address, grants, change, cookie=admin_cookie,
                                           headers={"X-Account-Id": str(operator)})[0], 409)
            self.assertEqual(self.post_json(address, grants, change, cookie=admin_cookie,
                                           headers={"Origin": "https://other.example"})[0], 403)
            denied = [("GET", "/history"), ("GET", "/history/1/image"), ("GET", "/history/1/file"), ("DELETE", "/history/1"),
                      ("POST", "/history"), ("GET", "/upscale/progress/" + "x" * 24),
                      ("GET", "/api/stamp/styles"), ("POST", "/api/stamp/preview?company=abc"),
                      ("POST", "/api/stamp/pages"), ("POST", "/api/stamp/document"),
                      ("POST", "/api/stamp/uyghur-draft"), ("POST", "/cutout"),
                      *(("POST", path) for path in (*SAM_REQUESTS, *MATTE_REQUESTS, *UPSCALE_SCALES))]
            for method, path in denied:
                with self.subTest(method=method, path=path):
                    self.assertEqual(request(address, method, path, cookie=cookie)[0], 403)
            upload = {"cookie": cookie, "headers": {"Content-Type": "application/octet-stream"},
                      "body": b"[]\n" + self.png}
            self.assertEqual(request(address, "POST", "/batch/cutout/emission", **upload)[0], 200)
            self.assertEqual(request(address, "POST", "/batch/cutout/manual", **upload)[0], 404)
            self.assertEqual(request(address, "POST", "/cutout/emission", **upload)[0], 403)
            status, _, body = self.post_json(address, grants, change, cookie=admin_cookie)
            self.assertEqual(status, 200, body)
            self.assertCountEqual(self.me(address, cookie)["permissions"], change["permissions"])
            self.assertEqual(request(address, "POST", "/batch/cutout/emission", **upload)[0], 403)
            self.assertEqual(request(address, "POST", "/cutout/manual", **upload)[0], 200)
            self.assertEqual(self.list_ids(address, cookie), [])
            self.assertEqual(self.post_json(address, grants, {"id": operator, "permissions": []},
                                           cookie=admin_cookie)[0], 200)
            self.assertEqual(self.me(address, cookie)["permissions"], [])
            self.assertEqual(request(address, "GET", "/history", cookie=cookie)[0], 403)
            self.assertEqual(request(address, "GET", "/config", cookie=cookie)[0], 403)
            self.assertEqual(self.me(address, admin_cookie), admin)


if __name__ == "__main__":
    unittest.main()
