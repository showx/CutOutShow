"""Serve the cutout workbench, using loopback by default."""

import argparse
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import parse_qsl

from PIL import Image

from accounts import AccountError, AccountStore, SECTION_LABELS, SESSION_SECONDS, default_database_path
from history_store import CHUNK_SIZE, MAX_METADATA_BYTES, MAX_PNG_BYTES, HistoryConflict, HistoryStore
from image_limits import MAX_OUTPUT_PIXELS, MAX_SOURCE_PIXELS, configure_image_limits, get_image_limits
from model_cpu import configure_cpu_threads, default_cpu_threads
from open_api_http import handle_open_api, is_open_api_path
from open_api_store import OpenApiStore
from pagination import parse_page, requested_page
from preview_queue import DEFAULT_MAX_WAITING, DEFAULT_MIN_FREE_MB, DEFAULT_WAIT_TIMEOUT, JobQueue, QueueRejected
from stamp_quality import export_options
from stamp_workspace import (
    DOCX_MIME, MAX_DOCX_BYTES, MAX_STAMP_HEADER, StampPages,
    query_fields, read_stamp_list, stamp_history_record, stamp_parameters, stamp_source_name, validate_company_name,
)

PREVIEW_MODULES = {
    "/workbench.js": "workbench.js",
    "/cutoutExport.js": "cutoutExport.js",
    "/workspaceFetch.js": "workspaceFetch.js",
    "/account.js": "account.js",
    "/accountSession.js": "accountSession.js",
    "/admin.js": "admin.js",
    "/open-api-admin.js": "openApiAdmin.js",
    "/adminAccounts.js": "adminAccounts.js",
    "/cutout-inspection.js": "cutoutInspection.js",
    "/image-viewport.js": "imageViewport.js",
    "/cutout-pen.js": "cutoutPen.js",
    "/cutout-sam.js": "cutoutSam.js",
    "/cutout-sam-panel.js": "cutoutSamPanel.js",
    "/upscale.js": "upscale.js",
    "/history.js": "history.js",
    "/stamp.js": "stamp.js",
}

STAMP_PREVIEW = "/api/stamp/preview"
STAMP_DOCUMENT = "/api/stamp/document"
STAMP_PAGES = "/api/stamp/pages"
STAMP_STYLES = "/api/stamp/styles"
STAMP_UYGHUR_DRAFT = "/api/stamp/uyghur-draft"

HISTORY_PATH = re.compile(r"/history/([1-9][0-9]{0,18})(/image|/file)?")

UPSCALE_SCALES = {"/upscale/2": 2, "/upscale/4": 4, "/upscale/8": 8}
UPSCALE_TOKEN = re.compile(r"[a-zA-Z0-9_-]{16,64}")

SAM_REQUESTS = {
    "/sam/image": ("application/octet-stream", 32 << 20),
    "/sam/box": ("application/json", 4 << 10),
    "/sam/points": ("application/json", 4 << 10),
    "/sam/composite": ("application/octet-stream", 160 << 20),
}

MATTE_REQUESTS = {
    "/cutout/subject": ("通用主体", "model", 33 << 20),
    "/cutout/modnet": ("MODNet", "modnet", 33 << 20),
    "/cutout/vitmatte": ("ViTMatte-S", "vitmatte", 129 << 20),
}

BATCH_CUTOUT_ROUTES = {"/cutout", "/cutout/auto", "/cutout/portrait", "/cutout/modnet", "/cutout/emission"}
WORKSPACE_SECTIONS = {
    "cutout": ("single",), "sam": ("single",), "batch": ("batch",),
    "upscale": ("upscale",), "history": ("history",), "config": ("single", "batch", "upscale"),
}


def model_family(model_path):
    if not model_path:
        return ""
    name = Path(model_path).name.lower()
    if "birefnet" in name:
        return "BiRefNet"
    if "isnet" in name:
        return "IS-Net"
    return "本地模型"


@dataclass
class SamImage:
    id: str
    owner_id: int
    digest: bytes
    source: Image.Image
    embedding: object
    point_key: tuple | None = None
    point_predictions: tuple | None = None


class UpscaleProgress:
    """One active request. Tile updates and HTTP polling run on different threads."""

    def __init__(self, token):
        self.token = token
        self.lock = threading.Lock()
        self.started = self.last_update = self.inference_start = time.monotonic()
        self.first_tile_end = None
        self.completed = self.total = 0

    def update(self, completed, total):
        with self.lock:
            now = time.monotonic()
            if completed == 0:
                self.inference_start = now
            elif completed == 1:
                self.first_tile_end = now
            self.completed, self.total, self.last_update = completed, total, now

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            done, total = self.completed, self.total
            remaining = None
            if 0 < done < total:
                # Exclude first-use model loading once a warm tile has finished.
                if done > 1 and self.first_tile_end is not None:
                    per_tile = (self.last_update - self.first_tile_end) / (done - 1)
                else:
                    per_tile = (self.last_update - self.inference_start) / done
                remaining = round(max(1.0, (total - done) * per_tile - (now - self.last_update)), 1)
            stage = "preparing" if not total else "encoding" if done == total else "inference"
            return {"stage": stage, "completed": done, "total": total,
                    "elapsed_seconds": round(now - self.started, 1), "remaining_seconds": remaining}


class Preview(BaseHTTPRequestHandler):
    # Bound stalled uploads and downloads while they occupy the processing slot.
    timeout = 60

    def respond(self, status, content_type, data, report=None, *, retry_after=None, stream_size=None, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if status != 204:
            self.send_header("Content-Length", str(len(data) if stream_size is None else stream_size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        if report:
            self.send_header("X-Cutout-Info", json.dumps(report, ensure_ascii=True, separators=(",", ":")))
        self.end_headers()
        if stream_size is None:
            self.wfile.write(data)
        else:
            shutil.copyfileobj(data, self.wfile, CHUNK_SIZE)
        if self.command == "POST" and status >= 400:
            # When a response rejects an upload early, closing a socket that
            # still has incoming data can replace its HTTP reply with a reset.
            # Give the client the reply first and briefly drain in-flight bytes.
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(.2)
                deadline = time.monotonic() + .4
                while time.monotonic() < deadline and self.rfile.read1(65536):
                    pass
            except OSError:
                pass

    def do_GET(self):
        if is_open_api_path(self.path):
            return handle_open_api(self)
        if self.path == "/":
            data = Path(__file__).with_name("preview.html").read_bytes()
            self.respond(200, "text/html; charset=utf-8", data)
        elif self.path.partition("?")[0] in ("/admin", "/admin/"):
            self.handle_account(admin_page=True)
        elif self.path == "/admin.css":
            css = Path(__file__).with_name("static") / "admin.css"
            self.respond(200, "text/css; charset=utf-8", css.read_bytes())
        elif self.path == "/cutout-studio.css":
            self.respond(200, "text/css; charset=utf-8", Path(__file__).with_name("preview.css").read_bytes())
        elif self.path == "/studio-poster.webp":
            poster = Path(__file__).with_name("static") / "studio-poster.webp"
            self.respond(200, "image/webp", poster.read_bytes())
        elif self.path in PREVIEW_MODULES:
            filename = PREVIEW_MODULES[self.path]
            module = Path(__file__).resolve().parent / "static" / filename
            if module.is_file():
                self.respond(200, "text/javascript; charset=utf-8", module.read_bytes())
            else:
                self.send_error(404)
        elif self.path == "/account/me" or self.path.partition("?")[0] == "/admin/accounts":
            self.handle_account()
        else:
            user = self.require_account()
            if user is not None:
                self.get_workspace(user)

    def get_workspace(self, user):
        owner = user["id"]
        if self.path.partition("?")[0] == "/history" or self.path.startswith("/history/"):
            self.handle_history(user)
        elif self.path == STAMP_STYLES:
            self.handle_stamp(owner, STAMP_STYLES, "")
        elif self.path.startswith("/upscale/progress/"):
            token = f"{owner}/" + self.path.removeprefix("/upscale/progress/")
            position = self.server.job_queue.position(token)
            progress = getattr(self.server, "active_upscale", None)
            if progress is not None and token == progress.token:
                self.respond(200, "application/json", json.dumps(progress.snapshot()).encode())
            elif position is None:
                self.respond(404, "application/json", b"{}")
            else:
                self.respond(200, "application/json", json.dumps({"stage": "queued", "position": position}).encode())
        elif self.path == "/config":
            config = {"model": bool(self.server.model), "portrait_model": bool(self.server.portrait_model),
                      "portrait_model_family": model_family(self.server.portrait_model),
                      "interactive_sam": self.server.sam_engine is not None,
                      "interactive_sam_points": self.server.sam_engine is not None}
            engines = getattr(self.server, "upscalers", {})
            limits = get_image_limits()
            config.update(modnet=getattr(self.server, "modnet", None) is not None,
                          vitmatte=getattr(self.server, "vitmatte", None) is not None,
                          upscale=bool(engines), upscale_progress=True,
                          upscale_models={name: name in engines for name in ("fast", "quality")},
                          max_source_pixels=limits.max_source_pixels, upscale_max_pixels=limits.max_output_pixels,
                          cpu_threads=self.server.cpu_threads, queue=self.server.job_queue.snapshot())
            self.respond(200, "application/json", json.dumps(config).encode())
        else:
            self.send_error(404)

    def prepare_sam_image(self, raw, owner):
        from glow_cli import read_source_image

        digest = hashlib.sha256(raw).digest()
        cached = self.server.sam_image
        if cached is None or cached.owner_id != owner or cached.digest != digest:
            image = read_source_image(io.BytesIO(raw))
            embedding = self.server.sam_engine.encode(image)
            cached = SamImage(secrets.token_urlsafe(24), owner, digest, image, embedding)
            self.server.sam_image = cached
        return json.dumps({"id": cached.id}).encode()

    def sam_response(self, length, owner):
        cached = self.server.sam_image
        if cached is not None and cached.owner_id != owner:
            cached = None
        if self.path == "/sam/composite":
            from sam_composite import SamSourceExpired, compose_request

            def source_for(image_id):
                return cached.source if cached is not None and cached.id == image_id else None

            try:
                return 200, "image/png", compose_request(self.rfile, length, source_for)
            except SamSourceExpired:
                return 410, "text/plain; charset=utf-8", "原图缓存已更换，请重新准备图片".encode()
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("接收的数据不完整，请重试")
        if self.path == "/sam/image":
            return 200, "application/json", self.prepare_sam_image(body, owner)
        try:
            request = json.loads(body)
        except ValueError as exc:
            raise ValueError("无法读取选区") from exc
        if not isinstance(request, dict) or not isinstance(request.get("id"), str):
            raise ValueError("缺少图片编号")
        if cached is None or cached.id != request["id"]:
            return 410, "text/plain; charset=utf-8", "原图缓存已更换，请重新准备图片".encode()
        engine = self.server.sam_engine
        if self.path == "/sam/points":
            from interactive_sam import point_coordinates, validate_candidate
            points = request.get("points")
            candidate = request.get("candidate", 0)
            validate_candidate(candidate)
            key = point_coordinates(points)
            if cached.point_key != key:
                predictions = engine.point_predictions(cached.embedding, points)
                cached.point_key, cached.point_predictions = key, predictions
            mask = engine.point_mask(cached.embedding, cached.point_predictions, candidate)
        else:
            box = request.get("box")
            if not isinstance(box, dict):
                raise ValueError("缺少框选范围")
            mask = engine.box(cached.embedding, box)
        output = io.BytesIO()
        mask.save(output, "PNG", compress_level=1)
        return 200, "image/png", output.getvalue()

    def matte_response(self, length, route):
        from material import validate_material_regions

        line = self.rfile.readline(min(length, 1 << 20))
        if not line.endswith(b"\n"):
            raise ValueError("图片或选区信息不完整，请重新提交")
        header = json.loads(line)
        if route in ("/cutout/subject", "/cutout/modnet"):
            source_size = length - len(line)
            if header != [] or not 1 <= source_size <= 32 << 20:
                raise ValueError("请选择 32 MB 以内的原图")
            source = self.read_image_part(source_size)
            if route == "/cutout/subject":
                from general_subject import cutout_subject
                result = cutout_subject(source, self.server.model)
            else:
                result = self.server.modnet.cutout(source)
        else:
            if not isinstance(header, dict):
                raise ValueError("无法读取精修信息")
            source_size, base_size = header.get("sourceBytes"), header.get("baseBytes")
            if (type(source_size) is not int or not 1 <= source_size <= 32 << 20
                    or type(base_size) is not int or not 0 <= base_size <= 96 << 20
                    or source_size + base_size + len(line) != length):
                raise ValueError("原图或抠图结果大小无效，请重新导入")
            regions = header.get("regions", [])
            if not isinstance(regions, list):
                raise ValueError("请重新圈选半透明区")
            validate_material_regions(regions)
            if any(region.get("kind", "material") != "material" for region in regions):
                raise ValueError("精修边缘仅接受半透明选区")
            source = self.read_image_part(source_size)
            base = self.read_image_part(base_size) if base_size else source
            if base.size != source.size:
                raise ValueError("抠图结果和原图尺寸需要一致")
            if base.getchannel("A").getextrema() in ((255, 255), (0, 0)):
                raise ValueError("请先抠出主体并应用结果，或导入有可见主体的透明 PNG")
            result = self.server.vitmatte.refine(source, base, regions)
        output = io.BytesIO()
        result.save(output, "PNG", compress_level=1)
        return 200, "image/png", output.getvalue()

    def read_image_part(self, size):
        from glow_cli import read_source_image

        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError("图片未接收完整，请重试")
        return read_source_image(io.BytesIO(raw))

    def upscale_response(self, length, engine, token, *, scale=None):
        progress = UpscaleProgress(token) if token else None
        self.server.active_upscale = progress
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("图片未接收完整，请重试")
            with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as source:
                result = engine.upscale(source, UPSCALE_SCALES[self.path] if scale is None else scale,
                                        on_progress=progress.update if progress else None)
            output = io.BytesIO()
            result.save(output, "PNG", compress_level=1)
            return 200, "image/png", output.getvalue()
        finally:
            self.server.active_upscale = None

    def handle_image_job(self, mime, limit, handler, label, *, available=True, token=None):
        if self.headers.get_content_type() != mime:
            self.respond(415, "text/plain; charset=utf-8", f"{label}请求格式不正确".encode())
            return
        if not available:
            self.respond(503, "text/plain; charset=utf-8", f"本机尚未配置{label}模型".encode())
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 1 <= length <= limit:
            self.respond(400, "text/plain; charset=utf-8", f"{label}数据为空或超过大小限制".encode())
            return
        try:
            with self.server.job_queue.slot(token=token):
                try:
                    result = handler(length)
                except (ValueError, KeyError, TypeError) as exc:
                    message = str(exc) if isinstance(exc, ValueError) else "选区或图片信息有误"
                    result = (400, "text/plain; charset=utf-8", message.encode())
                except (OSError, Image.DecompressionBombError):
                    result = (400, "text/plain; charset=utf-8", "无法读取图片，请选择符合尺寸要求的 PNG、JPEG 或 WebP".encode())
                except (RuntimeError, SystemExit, MemoryError):
                    result = (500, "text/plain; charset=utf-8", f"{label}运行失败，请检查可用内存和模型后重试".encode())
                # A slow download retains its PNG in memory until the write finishes.
                self.respond(*result)
        except QueueRejected as exc:
            self.respond(exc.status, "text/plain; charset=utf-8", str(exc).encode(),
                         retry_after=1 if exc.status in (429, 503) else None)

    def same_origin(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        if not host or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return False
        if host in (f"127.0.0.1:{port}", f"localhost:{port}"):
            expected = f"http://{host}"
        else:
            expected = f"https://{host}"
            if expected != os.environ.get("CUTOUT_PUBLIC_ORIGIN"):
                return False
        return self.headers.get("Origin") in (None, expected)

    def session_token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        session = cookies.get("cutout_session")
        return session.value if session else None

    def require_account(self):
        if not self.same_origin():
            self.respond(403, "text/plain; charset=utf-8", "请从本工作台发送请求".encode())
            return None
        try:
            user = self.server.accounts.resolve(self.session_token())
        except (sqlite3.Error, OSError) as exc:
            self.log_error("Account database: %s", exc)
            self.respond(503, "text/plain; charset=utf-8", "暂时无法确认登录状态，请稍后重试".encode())
            return None
        if user is None:
            self.respond(401, "text/plain; charset=utf-8", "请先登录账号".encode())
            return None
        route = self.path.partition("?")[0]
        if route.startswith("/api/stamp/"):
            sections = ("stamp",)
        else:
            sections = WORKSPACE_SECTIONS.get(route.removeprefix("/").partition("/")[0])
        if sections is None:
            self.send_error(404)
            return None
        if not any(section in user["permissions"] for section in sections):
            self.respond(403, "text/plain; charset=utf-8", "当前账号没有此栏目权限。".encode())
            return None
        return user

    def handle_account(self, *, admin_page=False):
        def reply(status, data, cookie=None):
            self.respond(status, "application/json; charset=utf-8", json.dumps(data).encode(), cookie=cookie)

        if not self.same_origin():
            reply(403, {"error": "请从本工作台访问账户"})
            return
        accounts = self.server.accounts
        token = self.session_token()
        try:
            if self.path == "/account/register":
                reply(403, {"error": "账号由管理员创建，请联系管理员。"})
                return
            if self.path == "/account/me":
                reply(200, {"user": accounts.resolve(token)})
                return
            path, _, query = self.path.partition("?")
            if admin_page or path in ("/admin/accounts", "/admin/accounts/permissions"):
                actor = accounts.resolve(token)
                if actor is None:
                    if admin_page:
                        self.send_response(302)
                        self.send_header("Location", "/")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    raise AccountError(401, "请先登录账号。")
                if actor["role"] != "admin":
                    raise AccountError(403, "只有管理员可以管理账号。")
                expected = self.headers.get("X-Account-Id")
                if expected is not None and expected != str(actor["id"]):
                    raise AccountError(409, "账户已变化，请刷新工作台。")
                if admin_page:
                    page = Path(__file__).with_name("admin.html").read_bytes()
                    self.respond(200, "text/html; charset=utf-8", page)
                    return
                if self.command == "GET":
                    try:
                        page_number = requested_page(query)
                    except ValueError as exc:
                        raise AccountError(400, str(exc)) from exc
                    reply(200, {**accounts.list_user_page(page_number), "sections": SECTION_LABELS})
                    return
            if self.headers.get_content_type() != "application/json":
                reply(415, {"error": "账户请求需要使用 JSON 格式"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError
                raw = self.rfile.read(size)
                fields = json.loads(raw.decode("utf-8"))
                if len(raw) != size or not isinstance(fields, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                reply(400, {"error": "账户请求格式无效"})
                return
            if self.path == "/admin/accounts":
                if set(fields) not in ({"username", "password"}, {"username", "password", "permissions"}):
                    raise AccountError(400, "请提供后台账号的用户名、密码和栏目权限。")
                user = accounts.create_user(fields["username"], fields["password"], fields.get("permissions", []))
                reply(201, {"user": user})
                return
            if self.path == "/admin/accounts/permissions":
                if set(fields) != {"id", "permissions"}:
                    raise AccountError(400, "请提供后台账号和栏目权限。")
                user = accounts.update_permissions(fields["id"], fields["permissions"])
                reply(200, {"user": user})
                return
            if self.path == "/account/logout":
                accounts.logout(token)
                user, new_token, age = None, "", 0
            else:
                user, new_token = accounts.login(fields.get("username"), fields.get("password"))
                accounts.logout(token)
                age = SESSION_SECONDS
            cookie = f"cutout_session={new_token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict"
            reply(200, {"user": user}, cookie)
        except AccountError as exc:
            if admin_page:
                self.respond(exc.status, "text/plain; charset=utf-8", str(exc).encode())
            else:
                reply(exc.status, {"error": str(exc)})
        except (sqlite3.Error, OSError) as exc:
            self.log_error("Account database: %s", exc)
            reply(503, {"error": "暂时无法访问账户，请稍后重试"})

    def receive_history(self, owner):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_PNG_BYTES + MAX_METADATA_BYTES:
            raise ValueError("历史记录为空或过大")
        header = self.rfile.readline(min(length, MAX_METADATA_BYTES))
        if not header.endswith(b"\n"):
            raise ValueError("历史记录信息未接收完整或过大")
        try:
            metadata = json.loads(header.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise ValueError("历史记录信息格式无效") from exc
        return self.server.history.save(metadata, self.rfile, length - len(header), owner)

    def handle_history(self, user):
        owner = user["id"]
        all_accounts = user["role"] == "admin"
        history = self.server.history
        try:
            # A long-running task must save to the identity displayed when it began.
            expected = self.headers.get("X-Account-Id")
            if (expected is not None or self.command != "GET") and expected != str(owner):
                self.respond(409, "text/plain; charset=utf-8", "账户已变化，请刷新工作台".encode())
                return
            if self.path == "/history" and self.command == "POST":
                if self.headers.get_content_type() != "application/octet-stream":
                    self.respond(415, "text/plain; charset=utf-8", "历史记录请求格式无效".encode())
                    return
                result = self.receive_history(owner)
                self.respond(200, "application/json", json.dumps(result).encode())
                return
            route, _, query = self.path.partition("?")
            if route == "/history" and self.command == "GET":
                fields = parse_qsl(query, keep_blank_values=True, max_num_fields=2)
                params = dict(fields)
                if len(params) != len(fields) or params.keys() - {"page", "kind"}:
                    raise ValueError("历史记录分页参数无效")
                page = history.list_page(owner, page=parse_page(params.get("page", "1")),
                                         kind=params.get("kind", "all"), all_accounts=all_accounts)
                # Older workbenches expect an array when requesting the bare list endpoint.
                self.respond(200, "application/json", json.dumps(page if query else page["items"]).encode())
                return
            path = HISTORY_PATH.fullmatch(self.path)
            if not path or int(path[1]) > 2**63 - 1:
                self.send_error(404)
                return
            row_id = int(path[1])
            if self.command == "GET" and path[2]:
                with history.open_result(row_id, owner, stamp=path[2] == "/file", all_accounts=all_accounts) as result:
                    if result is not None:
                        content_type, blob = result
                        self.respond(200, content_type, blob, stream_size=len(blob))
                        return
            elif self.command == "DELETE" and not path[2]:
                history.remove(row_id, owner)
                self.respond(204, "text/plain", b"")
                return
            self.send_error(404)
        except HistoryConflict as exc:
            self.respond(409, "text/plain; charset=utf-8", str(exc).encode())
        except ValueError as exc:
            self.respond(400, "text/plain; charset=utf-8", str(exc).encode())
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except (sqlite3.Error, OSError) as exc:
            self.log_error("SQLite history: %s", exc)
            self.respond(503, "text/plain; charset=utf-8", "无法读写本机历史记录，请检查数据库和磁盘空间".encode())

    def do_DELETE(self):
        if is_open_api_path(self.path):
            return handle_open_api(self)
        user = self.require_account()
        if user is None:
            return
        if self.path.startswith("/history/"):
            self.handle_history(user)
        else:
            self.send_error(404)

    def do_POST(self):
        if is_open_api_path(self.path):
            return handle_open_api(self)
        if self.path in ("/account/register", "/account/login", "/account/logout",
                         "/admin/accounts", "/admin/accounts/permissions"):
            self.handle_account()
            return
        user = self.require_account()
        if user is None:
            return
        owner = user["id"]
        route, _, query = self.path.partition("?")
        if route in (STAMP_PREVIEW, STAMP_DOCUMENT, STAMP_PAGES, STAMP_UYGHUR_DRAFT):
            self.handle_stamp(owner, route, query)
            return
        if self.path == "/history":
            self.handle_history(user)
            return
        if self.path in SAM_REQUESTS:
            self.handle_image_job(*SAM_REQUESTS[self.path], lambda size: self.sam_response(size, owner), "EfficientSAM",
                                  available=self.server.sam_engine is not None)
            return
        if self.path in UPSCALE_SCALES:
            engines = getattr(self.server, "upscalers", {})
            choice = self.headers.get("X-Upscale-Model", "quality" if "quality" in engines else "fast")
            if choice not in ("fast", "quality"):
                self.respond(400, "text/plain; charset=utf-8", "请选择有效的放大模型".encode())
                return
            token = self.headers.get("X-Upscale-Job")
            if token is not None and not UPSCALE_TOKEN.fullmatch(token):
                self.respond(400, "text/plain; charset=utf-8", "放大任务编号无效".encode())
                return
            if token is not None:
                token = f"{owner}/{token}"
            engine = engines.get(choice)
            self.handle_image_job("application/octet-stream", 32 << 20,
                                  lambda length: self.upscale_response(length, engine, token), "Real-ESRGAN",
                                  available=engine is not None, token=token)
            return
        batch = self.path.startswith("/batch/")
        cutout_route = self.path.removeprefix("/batch") if batch else self.path
        if batch and cutout_route not in BATCH_CUTOUT_ROUTES:
            self.send_error(404)
            return
        if cutout_route in MATTE_REQUESTS:
            label, name, limit = MATTE_REQUESTS[cutout_route]
            self.handle_image_job("application/octet-stream", limit,
                                  lambda size: self.matte_response(size, cutout_route), label,
                                  available=getattr(self.server, name, None) is not None)
            return
        if cutout_route not in ("/cutout", "/cutout/guided", "/cutout/portrait", "/cutout/auto", "/cutout/manual", "/cutout/emission") or self.headers.get_content_type() != "application/octet-stream":
            self.send_error(400)
            return
        if cutout_route == "/cutout/portrait" and not self.server.portrait_model:
            self.respond(400, "text/plain; charset=utf-8", "本机尚未配置人物抠图模型".encode())
            return
        if cutout_route == "/cutout/guided" and not self.server.model:
            self.respond(400, "text/plain; charset=utf-8", "未配置辅助模型".encode())
            return
        self.handle_image_job("application/octet-stream", 33 << 20,
                              lambda size: self.cutout_response(size, cutout_route, batch=batch), "抠图")

    def handle_stamp(self, owner, route, query, *, api_client=False):
        try:
            if route == STAMP_STYLES:
                from seal_fonts import list_seal_fonts
                from seal_renderer import list_seal_styles, list_text_effects

                with self.server.job_queue.slot():
                    catalog = {"default": "auto", "styles": list_seal_styles(),
                               "fonts": list_seal_fonts(), "effects": list_text_effects()}
                self.respond(200, "application/json", json.dumps(catalog).encode())
                return
            fields = query_fields(query)
            if route == STAMP_UYGHUR_DRAFT:
                if self.headers.get("Transfer-Encoding") or int(self.headers.get("Content-Length", 0)) != 0:
                    raise ValueError("生成维文草稿无需上传文件。")
                if fields.keys() != {"company"}:
                    raise ValueError("请提供一个公司全称以生成维文草稿。")
                company = validate_company_name(fields["company"])
                from stamp_uyghur import generate_uyghur_draft

                draft = generate_uyghur_draft(company)
                self.respond(200, "application/json", json.dumps({"uyghur": draft}).encode())
                return
            mime = self.headers.get_content_type()
            multiple = route == STAMP_DOCUMENT and mime == "application/octet-stream"
            # Older clients post a raw Word file and expect a Word file back.
            fmt = fields.pop("format", "jpg" if multiple else "docx") if route == STAMP_DOCUMENT else None
            if route == STAMP_DOCUMENT and fmt not in ("jpg", "docx", "pdf", "png"):
                raise ValueError("请从 JPG、Word、PDF 或 PNG 中选择导出格式。")
            if route == STAMP_DOCUMENT:
                expected = self.headers.get("X-Account-Id")
                if not api_client and expected is not None and expected != str(owner):
                    self.respond(409, "text/plain; charset=utf-8", "账户已变化，请刷新工作台".encode())
                    return
                source_name = stamp_source_name(fields.pop("name", "文档.docx"))
                options = export_options(fields, fmt)
            if multiple or route == STAMP_PAGES:
                if fields:
                    raise ValueError("盖章请求参数有误，请重试。")
            else:
                marks = [stamp_parameters(fields, allow_position=route == STAMP_DOCUMENT)]
            if route != STAMP_PREVIEW and not multiple and mime != DOCX_MIME:
                self.respond(415, "text/plain; charset=utf-8", "请选择 .docx 格式的 Word 文档。".encode())
                return
            length = int(self.headers.get("Content-Length", 0))
            limit = MAX_DOCX_BYTES + (MAX_STAMP_HEADER if multiple else 0)
            if route != STAMP_PREVIEW and not 1 <= length <= limit:
                raise ValueError("请选择 32 MB 以内的非空 Word 文档。")
            if route == STAMP_PREVIEW and length:
                raise ValueError("此请求无需上传文件。")
            with self.server.job_queue.slot():
                if route == STAMP_PREVIEW:
                    from seal_renderer import render_seal

                    self.respond(200, "image/png", marks[0].render(render_seal))
                    return
                if multiple:
                    marks, length = read_stamp_list(self.rfile, length)
                    if not 1 <= length <= MAX_DOCX_BYTES:
                        raise ValueError("请选择 32 MB 以内的非空 Word 文档。")
                document = self.rfile.read(length)
                if len(document) != length:
                    raise ValueError("Word 文档未接收完整，请重新上传。")
                cache_owner = ("api", owner) if api_client else owner
                if route == STAMP_PAGES:
                    pages = self.server.stamp_pages.preview(cache_owner, document)
                    self.respond(200, "application/json", json.dumps(pages, separators=(",", ":")).encode())
                    return
                content, result_type = self.server.stamp_pages.export(cache_owner, document, marks, fmt, **options)
                record = stamp_history_record(source_name, marks, fmt, result_type)
                self.server.history.save_stamp(owner, record, content)
                self.respond(200, result_type, content)
        except sqlite3.Error as exc:
            self.log_error("SQLite stamp history: %s", exc)
            self.respond(503, "text/plain; charset=utf-8", "无法保存盖章历史，请检查数据库和磁盘空间。".encode())
        except ValueError as exc:
            self.respond(400, "text/plain; charset=utf-8", str(exc).encode())
        except QueueRejected as exc:
            self.respond(exc.status, "text/plain; charset=utf-8", str(exc).encode(), retry_after=1)
        except RuntimeError as exc:
            self.respond(503, "text/plain; charset=utf-8", str(exc).encode())
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except (OSError, ImportError, MemoryError) as exc:
            self.log_error("Word stamp: %s", exc)
            self.respond(503, "text/plain; charset=utf-8",
                         "无法处理盖章请求，请检查印章模板、服务依赖和可用空间。".encode())

    def cutout_response(self, length, route, *, batch):
        from glow_cli import process_image

        # Older clients send a list of strokes. Region edits use a named payload.
        header = self.rfile.readline(min(length, 1 << 20))
        if not header.endswith(b"\n"):
            raise ValueError("选区或修补笔画过多")
        edits = json.loads(header)
        if batch and edits != []:
            raise ValueError("批量抠图仅接受原图。")
        if isinstance(edits, dict):
            strokes, regions = edits.get("strokes", []), edits.get("regions", [])
        else:
            strokes, regions = edits, []
        if not isinstance(strokes, list) or not isinstance(regions, list):
            raise ValueError("选区或修补笔画格式无效")
        if regions and route not in ("/cutout/portrait", "/cutout/auto", "/cutout/manual"):
            raise ValueError("请在自动精修、人物或手动模式使用路径和材质选区")
        raw = self.rfile.read(length - len(header))
        if len(raw) != length - len(header):
            raise ValueError("图片未接收完整，请重试")
        if len(raw) > 32 << 20:
            raise ValueError("请选择 32 MB 以内的图片")
        report = {}
        if route == "/cutout/auto":
            result = process_image(io.BytesIO(raw), strokes, self.server.portrait_model,
                                   mode="auto", regions=regions, report=report)
        elif route == "/cutout/portrait":
            result = process_image(io.BytesIO(raw), strokes, self.server.portrait_model,
                                   mode="portrait", regions=regions)
        elif route in ("/cutout/manual", "/cutout/emission"):
            result = process_image(io.BytesIO(raw), strokes, mode=route.rsplit("/", 1)[1], regions=regions)
        else:
            model = self.server.model if route == "/cutout/guided" else None
            result = process_image(io.BytesIO(raw), strokes, model)
        output = io.BytesIO()
        result.save(output, "PNG")
        return 200, "image/png", output.getvalue(), report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="本地抠图工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，容器内可使用 0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--history-db", type=Path,
                        default=default_database_path(),
                        help="账户和处理历史的 SQLite 数据库路径")
    parser.add_argument("--cpu-threads", type=int, default=default_cpu_threads(), help="模型推理使用的 CPU 线程数")
    parser.add_argument("--max-waiting", type=int, default=DEFAULT_MAX_WAITING, help="最多等待多少个请求（不含执行中）")
    parser.add_argument("--wait-timeout", type=int, default=DEFAULT_WAIT_TIMEOUT, help="请求最多排队多少秒")
    parser.add_argument("--min-free-mb", type=int, default=DEFAULT_MIN_FREE_MB,
                        help="系统或容器可用内存低于此值（MiB）时等待，0 关闭内存检查")
    parser.add_argument("--max-source-pixels", type=int, default=MAX_SOURCE_PIXELS, help="单张原图的像素上限")
    parser.add_argument("--max-output-pixels", type=int, default=MAX_OUTPUT_PIXELS, help="单张放大结果的像素上限")
    parser.add_argument("--model", type=Path, help="通用主体与图标辅助模型，也可用于人物抠图")
    parser.add_argument("--portrait-model", type=Path, help="优先用于人物抠图的本地 ONNX 模型")
    from preview_runtime import load_preview_defaults, runtime_directory
    model_dir = runtime_directory() / "models"
    parser.add_argument("--upscale-model", type=Path, default=model_dir / "RealESRGAN_x4plus.onnx",
                        help="高清放大的 Real-ESRGAN x4plus ONNX 模型")
    parser.add_argument("--upscale-fast-model", type=Path, default=model_dir / "realesr-general-x4v3.onnx",
                        help="快速放大的 Real-ESRGAN general-x4v3 ONNX 模型")
    parser.add_argument("--sam-encoder", type=Path, default=model_dir / "efficientsam_ti_encoder.onnx",
                        help="智能框选的 EfficientSAM-Ti ONNX 编码器")
    parser.add_argument("--sam-decoder", type=Path, default=model_dir / "efficientsam_ti_decoder.onnx",
                        help="智能框选的 EfficientSAM-Ti ONNX 解码器")
    parser.add_argument("--modnet-model", type=Path, default=model_dir / "modnet_photographic_portrait_matting.onnx",
                        help="快速人像抠图的 MODNet ONNX 模型")
    parser.add_argument("--vitmatte-model", type=Path, default=model_dir / "vitmatte-small-composition-1k",
                        help="ViTMatte-S 本地模型目录（配置、处理器、safetensors 权重）")
    parser.add_argument("--vitmatte-python", default="python3" if getattr(sys, "frozen", False) else sys.executable,
                        help="安装了 PyTorch 和 Transformers 的本机 Python")
    try:
        parser.set_defaults(**load_preview_defaults(model_dir))
    except ValueError as exc:
        parser.error(str(exc))
    args = parser.parse_args()
    try:
        cpu_threads = configure_cpu_threads(args.cpu_threads)
        configure_image_limits(args.max_source_pixels, args.max_output_pixels)
        job_queue = JobQueue(max_waiting=args.max_waiting, wait_timeout=args.wait_timeout, min_free_mb=args.min_free_mb)
    except ValueError as exc:
        parser.error(str(exc))
    # Import numerical libraries after configuring their native thread pools.
    from upscale import RealEsrganUpscaler
    for model_path in (args.model, args.portrait_model):
        if model_path is not None and not model_path.is_file():
            parser.error(f"找不到本地模型文件 {model_path}")
    portrait_model = args.portrait_model or args.model
    if portrait_model is None:
        portrait_model = next((model_dir / name for name in ("BiRefNet-general-lite.onnx", "BiRefNet_HR-matting.onnx")
                               if (model_dir / name).is_file()), None)
    onnx_available = find_spec("onnxruntime") is not None
    with ThreadingHTTPServer((args.host, args.port), Preview) as server:
        try:
            server.history = HistoryStore(args.history_db)
            server.accounts = AccountStore(server.history.path)
            server.open_api = OpenApiStore(server.history.path)
        except (sqlite3.Error, OSError) as exc:
            parser.error(f"无法打开历史数据库 {args.history_db}: {exc}")
        server.job_queue = job_queue
        server.stamp_pages = StampPages()
        server.cpu_threads = cpu_threads
        server.model = args.model if onnx_available else None
        server.portrait_model = portrait_model if onnx_available else None
        server.sam_engine = None
        server.sam_image = None
        server.modnet = server.vitmatte = None
        server.upscalers = {name: RealEsrganUpscaler(path)
                            for name, path in (("fast", args.upscale_fast_model), ("quality", args.upscale_model))
                            if onnx_available and path.is_file()}
        if onnx_available and args.modnet_model.is_file():
            from modnet import ModNet
            server.modnet = ModNet(args.modnet_model)
        if args.vitmatte_model.is_dir():
            from vitmatte_refine import ViTMatteWorker, vitmatte_available
            if vitmatte_available(args.vitmatte_python, args.vitmatte_model):
                server.vitmatte = ViTMatteWorker(args.vitmatte_python, args.vitmatte_model)
        if onnx_available and args.sam_encoder.is_file() and args.sam_decoder.is_file():
            from interactive_sam import EfficientSam
            server.sam_engine = EfficientSam(args.sam_encoder, args.sam_decoder)
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        finally:
            if server.vitmatte is not None:
                server.vitmatte.close()
