"""Image operations exposed to authenticated API clients."""

import io
from urllib.parse import parse_qsl


_CUTOUT_MODES = {"auto", "manual", "glow", "emission", "subject", "portrait", "modnet"}
_MODEL_FIELDS = {"subject": "model", "portrait": "portrait_model", "modnet": "modnet"}
_SCALES = {f"/api/v1/upscale/{scale}": scale for scale in (2, 4, 8)}
_IMAGE_LIMIT = 32 << 20


def _cutout(request, length, mode):
    from glow_cli import process_image

    report = {}
    if mode == "subject":
        from general_subject import cutout_subject
        result = cutout_subject(request.read_image_part(length), request.server.model)
    elif mode == "modnet":
        result = request.server.modnet.cutout(request.read_image_part(length))
    else:
        raw = request.rfile.read(length)
        if len(raw) != length:
            raise ValueError("图片未接收完整，请重试")
        model = getattr(request.server, "portrait_model", None) if mode in ("auto", "portrait") else None
        result = process_image(io.BytesIO(raw), [], model, mode=mode, report=report)
    output = io.BytesIO()
    result.save(output, "PNG", compress_level=1)
    return 200, "image/png", output.getvalue(), report


def handle_public_image(request):
    """Handle the raw binary upload after the API router has authorized its key."""
    route, _, query = request.path.partition("?")
    if (request.headers.get("Transfer-Encoding") is not None
            or len(request.headers.get_all("Content-Length", [])) != 1):
        request.respond(400, "text/plain; charset=utf-8", "请使用 Content-Length 指定图片字节数。".encode())
        return
    if route == "/api/v1/cutout":
        try:
            options = dict(parse_qsl(query, strict_parsing=True, keep_blank_values=True, max_num_fields=1))
            mode = options.get("mode", "auto")
            if options.keys() - {"mode"} or mode not in _CUTOUT_MODES:
                raise ValueError
        except ValueError:
            request.respond(400, "text/plain; charset=utf-8", "请选择有效的 mode 参数。".encode())
            return
        field = _MODEL_FIELDS.get(mode)
        available = field is None or getattr(request.server, field, None) is not None
        request.handle_image_job("application/octet-stream", _IMAGE_LIMIT,
                                 lambda length: _cutout(request, length, mode), "抠图", available=available)
    elif route in _SCALES:
        engines = getattr(request.server, "upscalers", {})
        models = request.headers.get_all("X-Upscale-Model", [])
        choice = models[0] if models else ("quality" if "quality" in engines else "fast")
        if query or len(models) > 1 or choice not in ("fast", "quality"):
            request.respond(400, "text/plain; charset=utf-8", "放大请求参数无效。".encode())
            return
        engine = engines.get(choice)
        request.handle_image_job("application/octet-stream", _IMAGE_LIMIT,
                                 lambda length: request.upscale_response(length, engine, None, scale=_SCALES[route]),
                                 "Real-ESRGAN", available=engine is not None)
    else:
        request.respond(404, "text/plain; charset=utf-8", "图像接口不存在。".encode())
