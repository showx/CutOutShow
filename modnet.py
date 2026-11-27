"""Fast photographic portrait matting using the local MODNet ONNX weights."""

import os
from threading import Lock

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps

from portrait import _model_input


def _input_size(size):
    width, height = size
    short, long = min(size), max(size)
    scale = 512 / short if long < 512 or short > 512 else 1
    # Avoid huge activation maps on panoramas and very narrow crops.
    scale = min(scale, 1536 / long)
    return tuple(max(32, int(side * scale) // 32 * 32) for side in (width, height))


def _cutout_pixels(source, preview, matte):
    alpha = matte.resize(source.size, Image.Resampling.BILINEAR)
    original = source.getchannel("A")
    if original.getextrema()[0] != 255:
        # The artist's existing transparency and straight RGB already describe
        # the foreground. Applying alpha twice would darken translucent fabric.
        alpha = ImageChops.darker(original, alpha)
        result = source.copy()
        result.putalpha(alpha)
    else:
        # Estimate the photographed background only from confident background
        # samples near the edge. The filter operates on premultiplied samples.
        backdrop = preview.copy()
        backdrop.putalpha(matte.point(lambda a: 255 if a < 6 else 0))
        backdrop = backdrop.convert("RGBa").filter(ImageFilter.GaussianBlur(6)).convert("RGBA")
        result = source.copy()
        result.putalpha(alpha)
        width, height = source.size
        stride = max(1, 131072 // width)
        for top in range(0, height, stride):
            bottom = min(height, top + stride)
            strip = (0, top, width, bottom)
            coverage = np.asarray(alpha.crop(strip))
            edge = (coverage > 0) & (coverage < 255)
            if not edge.any():
                continue
            sample_box = (0, top * matte.height / height, matte.width, bottom * matte.height / height)
            local = np.asarray(backdrop.resize((width, bottom - top), Image.Resampling.BILINEAR, box=sample_box))
            edge &= local[:, :, 3] > 4
            if not edge.any():
                continue
            pixels = np.array(result.crop(strip))
            observed = pixels[edge, :3].astype(np.float32)
            bg = local[edge, :3].astype(np.float32)
            weight = np.minimum(1, local[edge, 3].astype(np.float32) / 96)
            a = coverage[edge].astype(np.float32) / 255
            gain = weight * (1 - a) / np.maximum(a, .08)
            corrected = observed + np.clip((observed - bg) * gain[:, None], -128, 128)
            pixels[edge, :3] = np.rint(np.clip(corrected, 0, 255)).astype(np.uint8)
            result.paste(Image.fromarray(pixels), (0, top))
    result.paste((0, 0, 0, 0), mask=alpha.point(lambda a: 255 if a == 0 else 0))
    return result


class ModNet:
    def __init__(self, model_path):
        self.model_path = model_path
        self._session = None
        self._lock = Lock()

    def _load(self):
        with self._lock:
            if self._session is None:
                try:
                    import onnxruntime as ort

                    options = ort.SessionOptions()
                    options.intra_op_num_threads = min(4, os.cpu_count() or 1)
                    options.inter_op_num_threads = 1
                    self._session = ort.InferenceSession(
                        str(self.model_path), options, providers=["CPUExecutionProvider"]
                    )
                except Exception as exc:
                    raise ValueError("无法加载本地 MODNet 人像模型，请检查 ONNX 权重") from exc
            return self._session

    def cutout(self, image):
        if max(image.size) > 8192 or image.width * image.height > 24_000_000:
            raise ValueError("图片超过抠图尺寸上限")
        source = ImageOps.exif_transpose(image).convert("RGBA")
        if not source.getchannel("A").getbbox():
            return Image.new("RGBA", source.size)
        size = _input_size(source.size)
        filter_method = Image.Resampling.BICUBIC if max(size) > max(source.size) else Image.Resampling.BOX
        preview = _model_input(source).resize(size, filter_method)
        pixels = np.asarray(preview, dtype=np.float32) / 127.5 - 1
        tensor = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None])
        session = self._load()
        try:
            values, = session.run(None, {session.get_inputs()[0].name: tensor})
        except Exception as exc:
            raise ValueError("MODNet 人像抠图失败，请检查本地模型") from exc
        if values.shape != (1, 1, preview.height, preview.width) or not np.isfinite(values).all():
            raise ValueError("MODNet 返回了无效的人像蒙版")
        matte = Image.fromarray(np.rint(np.clip(values[0, 0], 0, 1) * 255).astype(np.uint8))
        return _cutout_pixels(source, preview, matte)
