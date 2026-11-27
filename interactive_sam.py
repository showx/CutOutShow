"""Point-and-box EfficientSAM uses a reusable full-image encoding per import."""

import math
import os
import threading
from dataclasses import dataclass

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class PreparedImage:
    size: tuple[int, int]
    preview_size: tuple[int, int]
    embedding: np.ndarray


def _bounds(box):
    if not isinstance(box, dict):
        raise ValueError("智能选框格式无效")
    values = tuple(box.get(key) for key in ("x", "y", "width", "height"))
    if any(type(v) not in (int, float) or not (0 <= v <= 1) for v in values):
        raise ValueError("智能选框坐标无效")
    x, y, width, height = values
    if x + width <= x or y + height <= y or x >= 1 or y >= 1 or x + width > 1.000001 or y + height > 1.000001:
        raise ValueError("请在原图内框出有面积的区域")
    return x, y, min(1, x + width), min(1, y + height)


def box_pixel_bounds(box, size):
    x, y, right, bottom = _bounds(box)
    width, height = size
    return math.floor(x * width), math.floor(y * height), math.ceil(right * width), math.ceil(bottom * height)


def point_coordinates(points):
    if not isinstance(points, list) or not 1 <= len(points) <= 6:
        raise ValueError("请在同一个对象上点选 1 到 6 个位置")
    coords = []
    for point in points:
        if not isinstance(point, dict):
            raise ValueError("点选位置无效")
        xy = (point.get("x"), point.get("y"))
        if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in xy):
            raise ValueError("请在原图范围内点选")
        coords.append(xy)
    return tuple(coords)


def validate_candidate(candidate):
    if type(candidate) is not int or not 0 <= candidate < 3:
        raise ValueError("请选择有效的候选轮廓")


class EfficientSam:
    def __init__(self, encoder_path, decoder_path):
        self.encoder_path = encoder_path
        self.decoder_path = decoder_path
        self._sessions = None
        self._lock = threading.Lock()

    def _load_sessions(self):
        with self._lock:
            if self._sessions is None:
                try:
                    import onnxruntime as ort

                    options = ort.SessionOptions()
                    options.intra_op_num_threads = min(4, os.cpu_count() or 1)
                    options.inter_op_num_threads = 1
                    self._sessions = tuple(
                        ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
                        for path in (self.encoder_path, self.decoder_path)
                    )
                except Exception as exc:
                    raise RuntimeError("无法加载智能框选模型，请检查本地 EfficientSAM 编码器和解码器") from exc
            return self._sessions

    def encode(self, image):
        width, height = image.size
        if min(width, height) < 1 or max(width, height) > 8192 or width * height > 24_000_000:
            raise ValueError("智能框选支持单边不超过 8192 像素、总计不超过 2400 万像素的图片")
        scale = min(1, 1024 / max(width, height))
        size = max(1, round(width * scale)), max(1, round(height * scale))
        preview = image if image.size == size else image.resize(size, Image.Resampling.LANCZOS)
        if preview.mode != "RGB":
            rgba = preview.convert("RGBA")
            preview = Image.new("RGB", size, (127, 127, 127))
            preview.paste(rgba, mask=rgba.getchannel("A"))
        pixels = np.asarray(preview, dtype=np.float32).transpose(2, 0, 1)[None] / 255
        encoder, _ = self._load_sessions()
        try:
            embedding, = encoder.run(["image_embeddings"], {"batched_images": pixels})
        except Exception as exc:
            raise RuntimeError("智能框选无法识别这张图片") from exc
        return PreparedImage(image.size, size, embedding)

    def box(self, prepared, box):
        x, y, right, bottom = _bounds(box)
        pw, ph = prepared.preview_size
        predictions, scores = self._decode(prepared, [(x * pw, y * ph), (right * pw, bottom * ph)], [2, 3])
        # A drag affects only the area inside the box, even if the network
        # extends its predicted object beyond it.
        return self._render(prepared, predictions[np.argmax(scores)], box_pixel_bounds(box, prepared.size))

    def point_predictions(self, prepared, points):
        pw, ph = prepared.preview_size
        coords = [(min(x * pw, pw - 1), min(y * ph, ph - 1)) for x, y in point_coordinates(points)]
        predictions, scores = self._decode(prepared, coords, [1] * len(coords))
        if len(scores) != 3:
            raise RuntimeError("智能点选模型未返回三个候选轮廓")
        return tuple(predictions[index] for index in np.argsort(-scores, kind="stable"))

    def point_mask(self, prepared, predictions, candidate):
        validate_candidate(candidate)
        width, height = prepared.size
        return self._render(prepared, predictions[candidate], (0, 0, width, height))

    def points(self, prepared, points, candidate=0):
        validate_candidate(candidate)
        return self.point_mask(prepared, self.point_predictions(prepared, points), candidate)

    def _decode(self, prepared, coords, labels):
        pw, ph = prepared.preview_size
        _, decoder = self._load_sessions()
        try:
            logits, scores = decoder.run(["output_masks", "iou_predictions"], {
                "image_embeddings": prepared.embedding,
                "batched_point_coords": np.array([[coords]], dtype=np.float32),
                "batched_point_labels": np.array([[labels]], dtype=np.float32),
                "orig_im_size": np.array([ph, pw], dtype=np.int64),
            })
        except Exception as exc:
            raise RuntimeError("智能选区失败，请重新选择") from exc
        if (logits.ndim != 5 or logits.shape[:2] != (1, 1) or scores.shape != logits.shape[:3] or scores.size == 0
                or logits.shape[-2:] != (ph, pw) or not np.isfinite(scores).all()):
            raise RuntimeError("智能框选模型输出无效")
        return logits[0, 0], scores[0, 0]

    @staticmethod
    def _render(prepared, prediction, bounds):
        if not np.isfinite(prediction).all():
            raise RuntimeError("智能框选模型输出无效")
        field = Image.fromarray(prediction)

        # Interpolate logits before thresholding at original resolution.
        pw, ph = prepared.preview_size
        width, height = prepared.size
        left, top, end_x, end_y = bounds
        output = Image.new("L", prepared.size)
        stride = max(1, 262144 // (end_x - left))
        for row in range(top, end_y, stride):
            stop = min(end_y, row + stride)
            source_box = (left * pw / width, row * ph / height, end_x * pw / width, stop * ph / height)
            values = field.resize((end_x - left, stop - row), Image.Resampling.BILINEAR, box=source_box)
            selected = np.asarray(values) >= 0
            output.paste(Image.fromarray(selected.astype(np.uint8) * 255), (left, row))
        return output
