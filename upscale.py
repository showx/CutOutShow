"""Tile-based CPU super-resolution for dynamic RGB Real-ESRGAN x4 ONNX models."""

from threading import Lock

import numpy as np
from PIL import Image, ImageOps

from image_limits import MAX_OUTPUT_PIXELS, check_source_size, get_image_limits
from model_cpu import session_options


_TILE = 96
_CONTEXT = 16


def output_size(size, scale):
    if type(scale) is not int or scale not in (2, 4, 8):
        raise ValueError("请选择 2 倍、4 倍或 8 倍放大")
    width, height = size
    check_source_size(size)
    max_pixels = get_image_limits().max_output_pixels
    if width * height * scale * scale > max_pixels:
        raise ValueError(f"放大结果不能超过 {max_pixels:,} 像素，请缩小原图或降低倍率")
    return width * scale, height * scale


def _extend_color(image, alpha):
    # Propagate visible colors into transparent pixels before RGB inference.
    # A coarse-to-fine fill avoids introducing the old matte color at the edge.
    visible = alpha.point(lambda a: 255 if a else 0)
    level = image.convert("RGB")
    if visible.getextrema()[0] == 255:
        return level
    levels = []
    while visible.getextrema()[0] == 0:
        levels.append((level, visible))
        masked = level.convert("RGBA")
        masked.putalpha(visible)
        smaller = tuple((side + 1) // 2 for side in level.size)
        reduced = masked.resize(smaller, Image.Resampling.BOX)
        level = reduced.convert("RGB")
        visible = reduced.getchannel("A").point(lambda a: 255 if a else 0)
    for original, mask in reversed(levels):
        level = level.resize(original.size, Image.Resampling.BILINEAR)
        level.paste(original, mask=mask)
    return level


class RealEsrganUpscaler:
    def __init__(self, path):
        self.path = path
        self._session = None
        self._lock = Lock()

    def _load(self):
        with self._lock:
            if self._session is None:
                try:
                    import onnxruntime as ort

                    options = session_options()
                    self._session = ort.InferenceSession(str(self.path), options, providers=["CPUExecutionProvider"])
                except Exception as exc:
                    raise RuntimeError("无法加载 Real-ESRGAN 超分模型，请检查 ONNX 权重") from exc
            return self._session

    def _predict(self, tile):
        session = self._load()
        pixels = np.asarray(tile, dtype=np.float32) / 255
        tensor = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None])
        try:
            result, = session.run(None, {session.get_inputs()[0].name: tensor})
        except Exception as exc:
            raise RuntimeError("超分模型运行失败，请确认模型支持动态尺寸的 RGB 输入") from exc
        if (not isinstance(result, np.ndarray) or result.shape != (1, 3, tile.height * 4, tile.width * 4)
                or result.dtype != np.float32 or not np.isfinite(result).all()):
            raise RuntimeError("超分模型输出无效，请使用 4 倍 RGB 浮点 ONNX 模型")
        rgb = result[0].transpose(1, 2, 0)
        return Image.fromarray(np.rint(np.clip(rgb, 0, 1) * 255).astype(np.uint8))

    def upscale(self, image, scale, *, on_progress=None):
        output_size(image.size, scale)
        source = ImageOps.exif_transpose(image).convert("RGBA")
        final_size = output_size(source.size, scale)
        alpha = source.getchannel("A")
        if not alpha.getbbox():
            result = Image.new("RGBA", final_size)
            if on_progress is not None:
                on_progress(1, 1)
            return result
        columns = range(0, source.width, _TILE)
        rows = range(0, source.height, _TILE)
        total = len(columns) * len(rows)
        completed = 0
        if on_progress is not None:
            on_progress(completed, total)
        rgb = _extend_color(source, alpha)
        tile_scale = min(scale, 4)
        result = Image.new("RGB", (source.width * tile_scale, source.height * tile_scale))
        for y in rows:
            for x in columns:
                right, bottom = min(x + _TILE, source.width), min(y + _TILE, source.height)
                left, top = max(0, x - _CONTEXT), max(0, y - _CONTEXT)
                padded_right = min(source.width, right + _CONTEXT)
                padded_bottom = min(source.height, bottom + _CONTEXT)
                tile = rgb.crop((left, top, padded_right, padded_bottom))
                prediction = self._predict(tile)
                if scale == 2:
                    # Resample with the neighboring pixels before trimming the overlap.
                    prediction = prediction.resize((tile.width * 2, tile.height * 2), Image.Resampling.LANCZOS)
                core = ((x - left) * tile_scale, (y - top) * tile_scale,
                        (right - left) * tile_scale, (bottom - top) * tile_scale)
                result.paste(prediction.crop(core), (x * tile_scale, y * tile_scale))
                completed += 1
                if on_progress is not None:
                    on_progress(completed, total)
        if scale == 8:
            result = result.resize(final_size, Image.Resampling.LANCZOS)
        alpha = alpha.resize(final_size, Image.Resampling.LANCZOS)
        result.putalpha(alpha)
        result.paste((0, 0, 0, 0), mask=alpha.point(lambda a: 255 if a == 0 else 0))
        return result
