"""Versioned integration endpoint and its session-only management routes."""

import json
import re
import sqlite3
from pathlib import Path

from open_api_images import handle_public_image
from pagination import requested_page
from stamp_workspace import validate_company_name


ADMIN_PATH = "/admin/open-api"
SCHEMA_PATH = "/api/v1/openapi.json"
_KEY_PATH = re.compile(r"/admin/open-api/keys/([1-9][0-9]{0,18})")
PUBLIC_ROUTES = {
    "/api/v1/cutout": ("POST", "cutout"),
    **{f"/api/v1/upscale/{scale}": ("POST", "upscale") for scale in (2, 4, 8)},
    "/api/v1/uyghur-draft": ("POST", "stamp"),
    "/api/v1/stamp/styles": ("GET", "stamp"),
    "/api/v1/stamp/preview": ("POST", "stamp"),
    "/api/v1/stamp/pages": ("POST", "stamp"),
    "/api/v1/stamp/document": ("POST", "stamp"),
}


def _read_object(request):
    try:
        size = int(request.headers.get("Content-Length", 0))
        if len(request.headers.get_all("Content-Length", [])) != 1 or not 0 < size <= 8192:
            raise ValueError
        raw = request.rfile.read(size)
        if len(raw) != size:
            raise ValueError
        fields = json.loads(raw.decode("utf-8"))
        if not isinstance(fields, dict):
            raise ValueError
    except (ValueError, RecursionError) as exc:
        raise ValueError("请求须为 8 KiB 以内的 UTF-8 JSON 对象。") from exc
    return fields


def _public(request, store):
    path, _, query = request.path.partition("?")
    route = PUBLIC_ROUTES.get(path)
    if route is None:
        return 404, {"error": "接口不存在。"}
    method, scope = route
    if request.command != method:
        return 405, {"error": f"请使用 {method} 请求此接口。"}
    authorization = request.headers.get_all("Authorization", [])
    scheme, _, token = authorization[0].partition(" ") if len(authorization) == 1 else ("", "", "")
    client = store.authenticate(token) if scheme.lower() == "bearer" else None
    if client is None:
        return 401, {"error": "开放 API 已关闭或调用密钥无效。"}
    if scope not in client["scopes"]:
        return 403, {"error": "此密钥没有该功能的调用权限。"}
    if scope in ("cutout", "upscale"):
        handle_public_image(request)
        return
    if path.startswith("/api/v1/stamp/"):
        request.handle_stamp(client["owner"], path.replace("/api/v1/", "/api/", 1), query, api_client=True)
        return
    if query:
        return 400, {"error": "请在 JSON 请求体中提供公司全称。"}
    if request.headers.get_content_type() != "application/json":
        return 415, {"error": "请使用 application/json 提交请求。"}
    fields = _read_object(request)
    if fields.keys() != {"company"}:
        raise ValueError("请提供 company 公司全称。")
    company = validate_company_name(fields["company"])
    from stamp_uyghur import generate_uyghur_draft

    return 200, {"uyghur": generate_uyghur_draft(company)}


def _admin(request, store):
    if not request.same_origin():
        return 403, {"error": "请从本工作台管理开放 API。"}
    user = request.server.accounts.resolve(request.session_token())
    if user is None:
        return 401, {"error": "请先登录管理员账号。"}
    if user.get("role") != "admin":
        return 403, {"error": "仅管理员可以管理开放 API。"}
    if request.command != "GET" and request.headers.get("X-Account-Id") != str(user["id"]):
        return 409, {"error": "账号已变化，请刷新工作台。"}
    route, _, query = request.path.partition("?")
    if route == ADMIN_PATH and request.command == "GET":
        page = requested_page(query)
        return 200, {"settings": store.settings(), **store.keys(page)}
    if request.command == "POST" and request.headers.get_content_type() != "application/json":
        return 415, {"error": "请使用 application/json 提交请求。"}
    if request.path == ADMIN_PATH + "/settings" and request.command == "POST":
        return 200, store.configure(_read_object(request))
    if request.path == ADMIN_PATH + "/keys" and request.command == "POST":
        fields = _read_object(request)
        if fields.keys() != {"name", "scopes"}:
            raise ValueError("请提供密钥名称和授权功能。")
        return 201, store.create_key(fields["name"], user["id"], fields["scopes"])
    match = _KEY_PATH.fullmatch(request.path)
    if match and request.command == "DELETE":
        key_id = int(match[1])
        if key_id < 2**63 and store.revoke_key(key_id):
            return 204, None
        return 404, {"error": "密钥不存在或已撤销。"}
    return 404, {"error": "管理接口不存在。"}


def handle_open_api(request):
    if (request.headers.get("Transfer-Encoding") is not None
            or len(request.headers.get_all("Content-Length", [])) > 1):
        request.respond(400, "application/json; charset=utf-8",
                        json.dumps({"error": "请使用单一 Content-Length 指定请求大小。"}).encode())
        return
    if request.path == SCHEMA_PATH and request.command == "GET":
        schema = Path(__file__).with_name("static") / "openapi.json"
        request.respond(200, "application/json; charset=utf-8", schema.read_bytes())
        return
    try:
        store = request.server.open_api
        if request.path.startswith("/api/v1/"):
            result = _public(request, store)
            if result is None:
                return
            status, data = result
        else:
            status, data = _admin(request, store)
    except ValueError as exc:
        status, data = 400, {"error": str(exc)}
    except (sqlite3.Error, ImportError):
        status, data = 503, {"error": "开放 API 暂时不可用。"}
    request.respond(status, "application/json; charset=utf-8", json.dumps(data).encode() if data is not None else b"")


def is_open_api_path(path):
    return path.partition("?")[0] == ADMIN_PATH or path.startswith((ADMIN_PATH + "/", "/api/v1/"))
