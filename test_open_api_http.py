import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from accounts import AccountStore
from open_api_http import ADMIN_PATH, PUBLIC_ROUTES, SCHEMA_PATH
from stamp_workspace import DOCX_MIME, StampPages
from test_account_http import request, service


class OpenApiHttpTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workbench.sqlite3"
        accounts = AccountStore(path)
        admin = accounts.create_first_admin("owner", "test-password")
        accounts.create_user("member", "test-password")
        self.address = self.enterContext(service(path))
        self.admin = {"Cookie": "cutout_session=" + accounts.login("owner", "test-password")[1],
                      "X-Account-Id": str(admin["id"])}
        self.member = {"Cookie": "cutout_session=" + accounts.login("member", "test-password")[1]}

    def post(self, path, fields, headers):
        return request(self.address, "POST", path, headers={"Content-Type": "application/json", **headers},
                       body=json.dumps(fields).encode())

    def test_only_same_origin_admin_can_manage(self):
        for headers, expected in (({}, 401), (self.member, 403),
                                  ({**self.admin, "Origin": "https://another.example"}, 403)):
            self.assertEqual(request(self.address, "GET", ADMIN_PATH, headers=headers)[0], expected)
            self.assertEqual(self.post(ADMIN_PATH + "/settings", {"enabled": True}, headers)[0], expected)
        status, _, body = request(self.address, "GET", ADMIN_PATH, headers=self.admin)
        self.assertEqual((status, json.loads(body)), (200, {"settings": {"enabled": False}, "keys": [],
                                                          "total": 0, "page": 1, "pageSize": 20}))
        stale = {**self.admin, "X-Account-Id": "2147483647"}
        self.assertEqual(self.post(ADMIN_PATH + "/keys", {"name": "app", "scopes": ["stamp"]}, stale)[0], 409)

    def test_key_pages_and_revoking_last_item(self):
        for n in range(21):
            status, _, _ = self.post(ADMIN_PATH + "/keys", {"name": str(n), "scopes": ["stamp"]}, self.admin)
            self.assertEqual(status, 201)

        def inventory(page):
            status, _, data = request(self.address, "GET", ADMIN_PATH + "?page=" + str(page), headers=self.admin)
            self.assertEqual(status, 200)
            return json.loads(data)

        first, last = inventory(1), inventory(2)
        self.assertEqual([key["name"] for key in first["keys"]], [str(n) for n in range(20, 0, -1)])
        self.assertEqual((last["page"], last["total"], len(last["keys"])), (2, 21, 1))
        key, = last["keys"]
        self.assertEqual(key["name"], "0")
        self.assertNotIn("key", key)
        self.assertEqual(request(self.address, "DELETE", f"{ADMIN_PATH}/keys/{key['id']}", headers=self.admin)[0], 204)
        self.assertEqual(inventory(2)["page"], 1)
        self.assertEqual(request(self.address, "GET", ADMIN_PATH + "?page=2", headers=self.member)[0], 403)
        self.assertEqual(request(self.address, "GET", ADMIN_PATH + "?page=0", headers=self.admin)[0], 400)

    def test_client_lifecycle_scope_and_workspace_isolation(self):
        route = "/api/v1/uyghur-draft"
        fields = {"company": "霍尔果斯示例商贸有限公司"}
        status, _, body = self.post(ADMIN_PATH + "/keys", {"name": "contracts", "scopes": ["stamp"]}, self.admin)
        self.assertEqual(status, 201, body)
        created = json.loads(body)
        client = {"Authorization": "Bearer " + created["key"], "Host": "integrations.example"}
        self.assertEqual(self.post(route, fields, client)[0], 401)
        self.assertEqual(self.post(ADMIN_PATH + "/settings", {"enabled": True}, self.admin)[0], 200)
        for denied in (self.admin, {}, {"Authorization": "Bearer invalid"}):
            self.assertEqual(self.post(route, fields, denied)[0], 401)
        status, _, body = self.post(route, fields, client)
        self.assertEqual(status, 200, body)
        self.assertIn("قورغاس", json.loads(body)["uyghur"])
        self.assertEqual(self.post("/api/v1/cutout", {}, client)[0], 403)
        self.assertEqual(self.post("/api/v1/upscale/2", {}, client)[0], 403)
        for path in ("/history", "/admin/accounts", ADMIN_PATH):
            self.assertEqual(request(self.address, "GET", path,
                                     headers={"Authorization": client["Authorization"]})[0], 401)
        self.assertEqual(self.post(route, {"company": " "}, client)[0], 400)
        self.assertEqual(self.post(route, fields, {**client, "Content-Type": "text/plain"})[0], 415)
        with patch("seal_renderer.render_seal", return_value=b"rendered") as render:
            status, headers, body = request(self.address, "POST", "/api/v1/stamp/preview?company=Example",
                                            headers=client)
            self.assertEqual((status, headers.get_content_type(), body), (200, "image/png", b"rendered"))
            self.assertEqual(render.call_args.args[0], "Example")
        _, _, inventory = request(self.address, "GET", ADMIN_PATH, headers=self.admin)
        self.assertNotIn(created["key"].encode(), inventory)
        self.assertEqual(json.loads(inventory)["keys"][0]["scopes"], ["stamp"])
        self.assertEqual(self.post(ADMIN_PATH + "/settings", {"enabled": False}, self.admin)[0], 200)
        self.assertEqual(self.post(route, fields, client)[0], 401)
        self.assertEqual(self.post(ADMIN_PATH + "/settings", {"enabled": True}, self.admin)[0], 200)
        self.assertEqual(self.post(route, fields, client)[0], 200)
        self.assertEqual(request(self.address, "DELETE", f"{ADMIN_PATH}/keys/{created['id']}",
                                 headers=self.admin)[0], 204)
        self.assertEqual(self.post(route, fields, client)[0], 401)

    def test_published_schema_matches_registered_operations(self):
        status, _, body = request(self.address, "GET", SCHEMA_PATH)
        self.assertEqual(status, 200)
        schema = json.loads(body)
        routes = {(schema["servers"][0]["url"] + path.replace("{scale}", str(scale)), method.upper())
                  for path, methods in schema["paths"].items() for method in methods for scale in (2, 4, 8)}
        self.assertEqual(routes, {(path, method) for path, (method, _) in PUBLIC_ROUTES.items()})
        self.assertEqual(schema["components"]["securitySchemes"]["bearerKey"]["scheme"], "bearer")

    def test_stamp_export_archives_to_key_owner(self):
        _, _, body = request(self.address, "GET", "/account/me", headers=self.member)
        member_id = json.loads(body)["user"]["id"]
        status, _, body = self.post(ADMIN_PATH + "/keys", {"name": "documents", "scopes": ["stamp"]}, self.admin)
        self.assertEqual(status, 201, body)
        secret = json.loads(body)["key"]
        self.post(ADMIN_PATH + "/settings", {"enabled": True}, self.admin)
        owner_id = int(self.admin["X-Account-Id"])
        headers = {"Authorization": "Bearer " + secret, "Content-Type": DOCX_MIME, "X-Account-Id": str(member_id)}
        with patch.object(StampPages, "export", return_value=(b"archived", DOCX_MIME)) as export:
            status, _, body = request(self.address, "POST", "/api/v1/stamp/document?company=Example",
                                      headers=headers, body=b"source")
            self.assertEqual((status, body), (200, b"archived"))
            self.assertEqual(export.call_args.args[0], ("api", owner_id))
        _, _, body = request(self.address, "GET", "/history", headers=self.admin)
        record, = json.loads(body)
        self.assertEqual((record["ownerId"], record["name"]), (owner_id, "文档.docx"))
        self.assertEqual(request(self.address, "GET", f"/history/{record['id']}/file", headers=self.admin)[2], b"archived")
