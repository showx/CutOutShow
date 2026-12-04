import http.client
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from accounts import AccountStore
from history_store import HistoryStore
from pagination import PAGE_SIZE
from preview import Preview


class QuietPreview(Preview):
    def log_message(self, *args):
        pass


@contextmanager
def running_service(path):
    with ThreadingHTTPServer(("127.0.0.1", 0), QuietPreview) as server:
        server.history = HistoryStore(path)
        server.accounts = AccountStore(path)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join()


def make_png(color):
    stream = io.BytesIO()
    Image.new("RGBA", (12, 10), color).save(stream, "PNG")
    return stream.getvalue()


class HistoryTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "history.sqlite3"
        self.png = make_png((123, 45, 67, 80))
        store = AccountStore(self.path)
        store.create_user("designer", "test-password", ["history"])
        user, token = store.login("designer", "test-password")
        self.headers = {"Cookie": f"cutout_session={token}", "X-Account-Id": str(user["id"])}

    def request(self, address, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*address, timeout=5)
        try:
            connection.request(method, path, body, {**self.headers, **(headers or {})})
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def save(self, address, metadata, png=None, *, headers=None):
        body = json.dumps(metadata, ensure_ascii=False).encode() + b"\n" + (self.png if png is None else png)
        return self.request(address, "POST", "/history", body,
                            {"Content-Type": "application/octet-stream", **(headers or {})})

    def records(self, address):
        status, _, body = self.request(address, "GET", "/history")
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_paged_history_scopes_and_filters_before_limiting(self):
        accounts = AccountStore(self.path)
        owner = int(self.headers["X-Account-Id"])
        admin = accounts.create_first_admin("manager", "test-password")["id"]
        _, token = accounts.login("manager", "test-password")
        admin_headers = {"Cookie": f"cutout_session={token}", "X-Account-Id": str(admin)}
        with running_service(self.path) as address:
            with closing(sqlite3.connect(self.path)) as db, db:
                def insert(account, metadata):
                    return db.execute("""INSERT INTO workspace_history(owner_id, created_at, metadata)
                                         VALUES (?, 1000, ?)""",
                                      (account, json.dumps(metadata) if metadata is not None else None)).lastrowid
                # All records tie on creation time. The oldest cutout predates the kind field.
                oldest = insert(owner, {"name": "legacy.png"})
                cutouts = [oldest]
                for i in range(PAGE_SIZE):
                    cutouts.append(insert(owner, {"name": f"{i}.png", "kind": "cutout"}))
                    insert(owner, {"name": f"{i}-2x.png", "kind": "upscale"})
                admin_cutout = insert(admin, {"name": "admin.png", "kind": "cutout"})
                insert(0, {"name": "unassigned.png"})
                insert(owner, None)

            def get_page(query, headers=None):
                status, _, body = self.request(address, "GET", "/history?" + query, headers=headers)
                self.assertEqual(status, 200, body)
                return json.loads(body)

            first = get_page("kind=cutout&page=1")
            self.assertEqual((first["total"], first["pageSize"], first["page"]), (PAGE_SIZE + 1, PAGE_SIZE, 1))
            self.assertEqual([r["id"] for r in first["items"]], cutouts[:0:-1])
            second = get_page("kind=cutout&page=99")
            self.assertEqual((second["page"], [r["id"] for r in second["items"]]), (2, [oldest]))
            admin_page = get_page("kind=cutout&page=1", admin_headers)
            self.assertEqual(admin_page["total"], PAGE_SIZE + 2)
            self.assertEqual(admin_page["items"][0]["id"], admin_cutout)
            self.assertEqual(admin_page["items"][1]["ownerName"], "designer")
            self.assertEqual(get_page("kind=stamp&page=99"),
                             {"items": [], "page": 1, "pageSize": PAGE_SIZE, "total": 0})
            self.assertEqual(len(self.records(address)), PAGE_SIZE)
            self.assertEqual(self.request(address, "DELETE", f"/history/{oldest}")[0], 204)
            after_delete = get_page("kind=cutout&page=2")
            self.assertEqual((after_delete["page"], after_delete["total"]), (1, PAGE_SIZE))
            for query in ("page=0", "page=-1", "page=x", "page=1&page=2", "kind=unknown"):
                self.assertEqual(self.request(address, "GET", "/history?" + query)[0], 400, query)

    def test_results_remain_available_to_a_new_service_on_the_same_database(self):
        upscale = {"kind": "upscale", "name": "商品.v2.png", "downloadName": "商品.v2-2x.png",
                   "scale": 2, "model": "fast", "width": 6, "height": 5, "outputWidth": 12,
                   "outputHeight": 10, "duration": "0.7 秒"}
        old_cutout = {"legacyId": 1, "createdAt": 1660000000000, "name": "商品.v2.png",
                      "mode": "手动抠图", "batch": True}
        with running_service(self.path) as first:
            status, _, body = self.save(first, upscale)
            self.assertEqual(status, 200, body)
            upscale_id = json.loads(body)["id"]
            status, _, body = self.save(first, old_cutout)
            self.assertEqual(status, 200, body)
            cutout_id = json.loads(body)["id"]
        with self.path.open("rb") as database:
            self.assertEqual(database.read(16), b"SQLite format 3\x00")

        with running_service(self.path) as second:
            records = self.records(second)
            self.assertEqual([item["id"] for item in records], [upscale_id, cutout_id])
            for key, value in upscale.items():
                self.assertEqual(records[0][key], value)
            self.assertGreater(records[0]["createdAt"], old_cutout["createdAt"])
            for key in ("name", "mode", "createdAt", "batch"):
                self.assertEqual(records[1][key], old_cutout[key])
            status, mime, image = self.request(second, "GET", f"/history/{upscale_id}/image")
            self.assertEqual((status, mime, image), (200, "image/png", self.png))
            self.assertEqual(self.request(second, "DELETE", f"/history/{upscale_id}")[0], 204)
            self.assertEqual(self.request(second, "GET", f"/history/{upscale_id}/image")[0], 404)
            self.assertEqual(self.request(second, "GET", f"/history/{cutout_id}/image")[2], self.png)

    def test_concurrent_migration_retries_and_reused_browser_ids(self):
        legacy = {"legacyId": 7, "createdAt": 1660000000123, "name": "old.png", "mode": "自动抠图"}
        different = make_png((123, 45, 67, 81))
        with running_service(self.path) as address:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(self.save, address, legacy) for _ in range(4)]
                replies = [future.result() for future in futures]
            self.assertTrue(all(status == 200 for status, _, _ in replies), replies)
            records = self.records(address)
            self.assertEqual(len(records), 1)
            first_id = records[0]["id"]
            self.assertEqual({json.loads(body)["id"] for _, _, body in replies}, {first_id})
            status, _, body = self.save(address, legacy, different)
            self.assertEqual(status, 200, body)
            second_id = json.loads(body)["id"]
            self.assertNotEqual(first_id, second_id)
            self.assertEqual(self.request(address, "DELETE", f"/history/{first_id}")[0], 204)

        with running_service(self.path) as address:
            status, _, body = self.save(address, legacy)
            self.assertEqual(status, 200, body)
            self.assertEqual(json.loads(body), {"id": first_id, "deleted": True})
            self.assertEqual([row["id"] for row in self.records(address)], [second_id])
            self.assertEqual(self.request(address, "GET", f"/history/{second_id}/image")[2], different)

    def test_rejected_requests_leave_history_unmodified(self):
        metadata = {"name": "demo.png", "mode": "自动抠图"}
        with running_service(self.path) as address:
            self.assertEqual(self.save(address, metadata, b"not a PNG")[0], 400)
            self.assertEqual(self.save(address, metadata, self.png[:40])[0], 400)
            status, _, _ = self.request(address, "POST", "/history", b"invalid json\n" + self.png,
                                        {"Content-Type": "application/octet-stream"})
            self.assertEqual(status, 400)
            self.assertEqual(self.save(address, metadata, headers={"Content-Type": "text/plain"})[0], 415)
            cross_origin = {"Origin": "https://example.invalid"}
            self.assertEqual(self.save(address, metadata, headers=cross_origin)[0], 403)
            self.assertEqual(self.records(address), [])
            status, _, body = self.save(address, metadata)
            self.assertEqual(status, 200, body)
            record_id = json.loads(body)["id"]
            self.assertEqual(self.request(address, "DELETE", f"/history/{record_id}", headers=cross_origin)[0], 403)
            self.assertEqual(self.request(address, "GET", f"/history/{record_id}/image")[2], self.png)

    def test_retrying_a_save_preserves_distinct_generation_events(self):
        first_id = "4e6fd4b8-0644-4482-adbb-720c487c85dc"
        second_id = "13ebdf26-0a9f-4fab-bb22-07d856e35800"
        with running_service(self.path) as address:
            saved_ids = []
            for job_id in (first_id, first_id, second_id):
                metadata = {"kind": "cutout", "mode": "自动抠图", "name": "same.png", "requestId": job_id}
                status, _, body = self.save(address, metadata)
                self.assertEqual(status, 200, body)
                saved_ids.append(json.loads(body)["id"])
            self.assertEqual(saved_ids[0], saved_ids[1])
            self.assertNotEqual(saved_ids[0], saved_ids[2])
            self.assertEqual(len(self.records(address)), 2)


if __name__ == "__main__":
    unittest.main()
