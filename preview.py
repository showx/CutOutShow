"""Serve the local cutout workbench on the loopback interface."""

import argparse
import hashlib
import io
import json
import os
import secrets
import socket
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path

from PIL import Image

from glow_cli import process_image, read_source_image
from material import validate_material_regions

PREVIEW_MODULES = {
    "/cutout-inspection.js": "cutoutInspection.js",
    "/image-viewport.js": "imageViewport.js",
    "/cutout-pen.js": "cutoutPen.js",
    "/cutout-sam.js": "cutoutSam.js",
    "/cutout-sam-panel.js": "cutoutSamPanel.js",
}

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
    digest: bytes
    source: Image.Image
    embedding: object
    point_key: tuple | None = None
    point_predictions: tuple | None = None


class Preview(BaseHTTPRequestHandler):
    slot = threading.Lock()

    def respond(self, status, content_type, data, report=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if report:
            self.send_header("X-Cutout-Info", json.dumps(report, ensure_ascii=True, separators=(",", ":")))
        self.end_headers()
        self.wfile.write(data)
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
        if self.path == "/":
            data = Path(__file__).with_name("preview.html").read_bytes()
            self.respond(200, "text/html; charset=utf-8", data)
        elif self.path == "/cutout-studio.css":
            self.respond(200, "text/css; charset=utf-8", Path(__file__).with_name("preview.css").read_bytes())
        elif self.path in PREVIEW_MODULES:
            filename = PREVIEW_MODULES[self.path]
            module = Path(__file__).resolve().parent / "static" / filename
            if module.is_file():
                self.respond(200, "text/javascript; charset=utf-8", module.read_bytes())
            else:
                self.send_error(404)
        elif self.path == "/config":
            config = {"model": bool(self.server.model), "portrait_model": bool(self.server.portrait_model),
                      "portrait_model_family": model_family(self.server.portrait_model),
                      "interactive_sam": self.server.sam_engine is not None,
                      "interactive_sam_points": self.server.sam_engine is not None}
            config.update(modnet=getattr(self.server, "modnet", None) is not None,
                          vitmatte=getattr(self.server, "vitmatte", None) is not None)
            self.respond(200, "application/json", json.dumps(config).encode())
        else:
            self.send_error(404)

    def cached_sam_source(self, image_id):
        cached = self.server.sam_image
        return cached.source if cached is not None and cached.id == image_id else None

    def prepare_sam_image(self, raw):
        digest = hashlib.sha256(raw).digest()
        cached = self.server.sam_image
        if cached is None or cached.digest != digest:
            image = read_source_image(io.BytesIO(raw))
            embedding = self.server.sam_engine.encode(image)
            cached = SamImage(secrets.token_urlsafe(24), digest, image, embedding)
            self.server.sam_image = cached
        return json.dumps({"id": cached.id}).encode()

    def sam_response(self, length):
        if self.path == "/sam/composite":
            from sam_composite import SamSourceExpired, compose_request
            try:
                return 200, "image/png", compose_request(self.rfile, length, self.cached_sam_source)
            except SamSourceExpired:
                return 410, "text/plain; charset=utf-8", "原图缓存已更换，请重新准备图片".encode()
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("接收的数据不完整，请重试")
        if self.path == "/sam/image":
            return 200, "application/json", self.prepare_sam_image(body)
        try:
            request = json.loads(body)
        except ValueError as exc:
            raise ValueError("无法读取选区") from exc
        if not isinstance(request, dict) or not isinstance(request.get("id"), str):
            raise ValueError("缺少图片编号")
        cached = self.server.sam_image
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

    def matte_response(self, length):
        line = self.rfile.readline(min(length, 1 << 20))
        if not line.endswith(b"\n"):
            raise ValueError("图片或选区信息不完整，请重新提交")
        header = json.loads(line)
        if self.path in ("/cutout/subject", "/cutout/modnet"):
            source_size = length - len(line)
            if header != [] or not 1 <= source_size <= 32 << 20:
                raise ValueError("请选择 32 MB 以内的原图")
            source = self.read_image_part(source_size)
            if self.path == "/cutout/subject":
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
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError("图片未接收完整，请重试")
        return read_source_image(io.BytesIO(raw))

    def handle_model_request(self, mime, limit, engine, handler, label):
        if self.headers.get_content_type() != mime:
            self.respond(415, "text/plain; charset=utf-8", f"{label}请求格式不正确".encode())
            return
        if engine is None:
            self.respond(503, "text/plain; charset=utf-8", f"本机尚未配置{label}模型".encode())
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 1 <= length <= limit:
            self.respond(400, "text/plain; charset=utf-8", f"{label}数据为空或超过大小限制".encode())
            return
        if not self.slot.acquire(blocking=False):
            self.respond(429, "text/plain; charset=utf-8", "另一张图正在处理，请稍后重试".encode())
            return
        try:
            result = handler(length)
        except ValueError as exc:
            result = (400, "text/plain; charset=utf-8", str(exc).encode())
        except (OSError, Image.DecompressionBombError):
            result = (400, "text/plain; charset=utf-8", "无法读取图片，请选择符合尺寸要求的 PNG、JPEG 或 WebP".encode())
        except (RuntimeError, SystemExit):
            result = (500, "text/plain; charset=utf-8", f"{label}运行失败，请检查本机模型和运行环境后重试".encode())
        finally:
            self.slot.release()
        self.respond(*result)

    def same_origin(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        return (host in (f"127.0.0.1:{port}", f"localhost:{port}")
                and self.headers.get("Sec-Fetch-Site") != "cross-site"
                and self.headers.get("Origin") in (None, f"http://{host}"))

    def do_POST(self):
        if not self.same_origin():
            self.respond(403, "text/plain; charset=utf-8", "仅支持本地页面发送的请求".encode())
            return
        if self.path in SAM_REQUESTS:
            self.handle_model_request(*SAM_REQUESTS[self.path], self.server.sam_engine, self.sam_response, "EfficientSAM")
            return
        if self.path in MATTE_REQUESTS:
            label, name, limit = MATTE_REQUESTS[self.path]
            self.handle_model_request("application/octet-stream", limit, getattr(self.server, name, None),
                                      self.matte_response, label)
            return
        if self.path not in ("/cutout", "/cutout/guided", "/cutout/portrait", "/cutout/auto", "/cutout/manual", "/cutout/emission") or self.headers.get_content_type() != "application/octet-stream":
            self.send_error(400)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= (33 << 20):
                raise ValueError("请选择 32 MB 以内的图片")
            portrait = self.path == "/cutout/portrait"
            if portrait and not self.server.portrait_model:
                raise ValueError("本机尚未配置人物抠图模型")
            if self.path == "/cutout/guided" and not self.server.model:
                raise ValueError("未配置辅助模型")
            if not self.slot.acquire(blocking=False):
                self.respond(429, "text/plain; charset=utf-8", "另一张图正在处理，请稍后重试".encode())
                return
            try:
                # Older clients send a list of strokes. Region edits use a named payload.
                header = self.rfile.readline(min(length, 1 << 20))
                if not header.endswith(b"\n"):
                    raise ValueError("选区或修补笔画过多")
                edits = json.loads(header)
                if isinstance(edits, dict):
                    strokes, regions = edits.get("strokes", []), edits.get("regions", [])
                else:
                    strokes, regions = edits, []
                if not isinstance(strokes, list) or not isinstance(regions, list):
                    raise ValueError("选区或修补笔画格式无效")
                if regions and self.path not in ("/cutout/portrait", "/cutout/auto", "/cutout/manual"):
                    raise ValueError("请在自动精修、人物或手动模式使用路径和材质选区")
                raw = self.rfile.read(length - len(header))
                if len(raw) > 32 << 20:
                    raise ValueError("请选择 32 MB 以内的图片")
                report = {}
                if self.path == "/cutout/auto":
                    result = process_image(io.BytesIO(raw), strokes, self.server.portrait_model,
                                           mode="auto", regions=regions, report=report)
                elif portrait:
                    result = process_image(io.BytesIO(raw), strokes, self.server.portrait_model,
                                           mode="portrait", regions=regions)
                elif self.path in ("/cutout/manual", "/cutout/emission"):
                    result = process_image(io.BytesIO(raw), strokes, mode=self.path.rsplit("/", 1)[1], regions=regions)
                else:
                    model = self.server.model if self.path == "/cutout/guided" else None
                    result = process_image(io.BytesIO(raw), strokes, model)
                output = io.BytesIO()
                result.save(output, "PNG")
            finally:
                self.slot.release()
        except (ValueError, KeyError, TypeError, OSError, Image.DecompressionBombError, SystemExit) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "处理失败，请检查原图和本地模型"
            self.respond(400, "text/plain; charset=utf-8", message.encode())
            return
        self.respond(200, "image/png", output.getvalue(), report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="本地抠图工作台")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--model", type=Path, help="通用主体与图标辅助模型，也可用于人物抠图")
    parser.add_argument("--portrait-model", type=Path, help="优先用于人物抠图的本地 ONNX 模型")
    model_dir = Path(__file__).resolve().parent / "models"
    parser.add_argument("--sam-encoder", type=Path, default=model_dir / "efficientsam_ti_encoder.onnx",
                        help="智能框选的 EfficientSAM-Ti ONNX 编码器")
    parser.add_argument("--sam-decoder", type=Path, default=model_dir / "efficientsam_ti_decoder.onnx",
                        help="智能框选的 EfficientSAM-Ti ONNX 解码器")
    parser.add_argument("--modnet-model", type=Path, default=model_dir / "modnet_photographic_portrait_matting.onnx",
                        help="快速人像抠图的 MODNet ONNX 模型")
    parser.add_argument("--vitmatte-model", type=Path, default=model_dir / "vitmatte-small-composition-1k",
                        help="ViTMatte-S 本地模型目录（配置、处理器、safetensors 权重）")
    parser.add_argument("--vitmatte-python", default=os.environ.get("CUTOUT_VITMATTE_PYTHON") or sys.executable,
                        help="安装了 PyTorch 和 Transformers 的本机 Python")
    from preview_runtime import load_preview_defaults
    parser.set_defaults(**load_preview_defaults(model_dir))
    args = parser.parse_args()
    for model_path in (args.model, args.portrait_model):
        if model_path is not None and not model_path.is_file():
            parser.error(f"找不到本地模型文件 {model_path}")
    portrait_model = args.portrait_model or args.model
    if portrait_model is None:
        portrait_model = next((model_dir / name for name in ("BiRefNet-general-lite.onnx", "BiRefNet_HR-matting.onnx")
                               if (model_dir / name).is_file()), None)
    onnx_available = find_spec("onnxruntime") is not None
    with ThreadingHTTPServer(("127.0.0.1", args.port), Preview) as server:
        server.model = args.model if onnx_available else None
        server.portrait_model = portrait_model if onnx_available else None
        server.sam_engine = None
        server.sam_image = None
        server.modnet = server.vitmatte = None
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
