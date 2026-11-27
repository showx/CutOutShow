# -*- coding: utf-8 -*-
"""Local subject mask for one-click cutout.

BiRefNet_HR-matting (MIT, commercial use) is the default. A file name
containing "hr" is run at 2048 pixels; other BiRefNet files use 1024.
IS-Net general-use still works when the file name contains "isnet".
This script never contacts a network.

Matting models already predict a soft edge, so their alpha is kept. Other
models get a light guided filter that follows the full-resolution color.
"""

import argparse
import os
import sys

import numpy as np
import onnxruntime as ort
from PIL import Image


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def model_name(model_path: str) -> str:
    return os.path.basename(model_path).lower()


def uses_imagenet(model_path: str) -> bool:
    return "birefnet" in model_name(model_path)


def model_side(model_path: str) -> int:
    if "hr" in model_name(model_path):
        return 2048
    return 1024


def box_mean(src: np.ndarray, radius: int) -> np.ndarray:
    window = 2 * radius + 1
    padded = np.pad(np.asarray(src, dtype=np.float64), radius, mode="reflect")
    integral = np.cumsum(np.cumsum(padded, axis=0), axis=1)
    integral = np.pad(integral, ((1, 0), (1, 0)))
    height, width = src.shape
    y = np.arange(height)
    x = np.arange(width)
    y0, y1 = y, y + window
    x0, x1 = x, x + window
    total = (
        integral[y1[:, None], x1[None, :]]
        - integral[y0[:, None], x1[None, :]]
        - integral[y1[:, None], x0[None, :]]
        + integral[y0[:, None], x0[None, :]]
    )
    return total / float(window * window)


def guided_filter(guide: np.ndarray, src: np.ndarray, radius: int, eps: float) -> np.ndarray:
    mean_i = box_mean(guide, radius)
    mean_p = box_mean(src, radius)
    cov = box_mean(guide * src, radius) - mean_i * mean_p
    var = np.maximum(box_mean(guide * guide, radius) - mean_i * mean_i, 0.0)
    a = np.nan_to_num(cov / (var + eps), nan=0.0, posinf=0.0, neginf=0.0)
    b = np.nan_to_num(mean_p - a * mean_i, nan=0.0, posinf=0.0, neginf=0.0)
    refined = box_mean(a, radius) * guide + box_mean(b, radius)
    return np.nan_to_num(refined, nan=0.0, posinf=1.0, neginf=0.0)


def refine_mask(rgb: Image.Image, pred: np.ndarray) -> np.ndarray:
    sample = np.asarray(rgb).astype(np.float32) / 255.0
    guide = 0.299 * sample[:, :, 0] + 0.587 * sample[:, :, 1] + 0.114 * sample[:, :, 2]
    short = min(pred.shape)
    radius = int(np.clip(round(short / 512), 1, 3))
    refined = guided_filter(guide, pred.astype(np.float32), radius, 1e-4)
    return np.clip(refined, 0.0, 1.0)


def forward_mask(session: ort.InferenceSession, rgb: Image.Image, model_path: str) -> np.ndarray:
    width, height = rgb.size
    side = model_side(model_path)
    scale = side / max(width, height)
    fitted_w = max(1, int(round(width * scale)))
    fitted_h = max(1, int(round(height * scale)))
    fitted = rgb.resize((fitted_w, fitted_h), Image.Resampling.LANCZOS)
    sample = np.asarray(rgb)
    corners = np.stack([sample[0, 0], sample[0, -1], sample[-1, 0], sample[-1, -1]]).mean(axis=0)
    pad = tuple(int(channel) for channel in corners)
    canvas = Image.new("RGB", (side, side), pad)
    offset_x = (side - fitted_w) // 2
    offset_y = (side - fitted_h) // 2
    canvas.paste(fitted, (offset_x, offset_y))
    pixels = np.asarray(canvas).astype(np.float32)
    peak = float(np.max(pixels))
    if peak < 1e-6:
        peak = 1e-6
    pixels = pixels / peak
    if uses_imagenet(model_path):
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        pixels = (pixels - mean) / std
    else:
        pixels -= 0.5
    batch = np.transpose(pixels, (2, 0, 1))[None, ...]
    name = session.get_inputs()[0].name
    try:
        outputs = session.run(None, {name: batch})
    except Exception:
        fail("抠图模型输出异常")
    pred = np.asarray(outputs[0], dtype=np.float32)
    if pred.ndim == 4:
        pred = pred[0, 0]
    elif pred.ndim == 3:
        pred = pred[0]
    else:
        fail("抠图模型输出异常")
    pred = np.nan_to_num(pred, nan=0.0, posinf=1.0, neginf=0.0)
    if float(np.min(pred)) < 0.0 or float(np.max(pred)) > 1.0:
        pred = 1.0 / (1.0 + np.exp(-np.clip(pred, -50.0, 50.0)))
    pred = np.clip(pred, 0.0, 1.0)
    cropped = np.ascontiguousarray(pred[offset_y:offset_y + fitted_h, offset_x:offset_x + fitted_w])
    if (fitted_w, fitted_h) != (width, height):
        gray = Image.fromarray((cropped * 255).astype(np.uint8), mode="L")
        gray = gray.resize((width, height), Image.Resampling.LANCZOS)
        cropped = np.asarray(gray).astype(np.float32) / 255.0
    return np.clip(cropped, 0.0, 1.0)


def tile_positions(length: int, tile: int, overlap: int) -> list[int]:
    if length <= tile:
        return [0]
    step = max(1, tile - overlap)
    positions = list(range(0, length - tile + 1, step))
    last = length - tile
    if positions[-1] != last:
        positions.append(last)
    return positions


def open_subject_session(model_path):
    """Load the configured CPU model once per job."""
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(4, os.cpu_count() or 1)
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    try:
        return ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
    except Exception as exc:
        raise ValueError("抠图模型无法加载") from exc


def subject_guidance(image: Image.Image, model_path) -> np.ndarray:
    """Predict full-frame subject coverage with the installed CPU model."""
    return forward_mask(open_subject_session(model_path), image.convert("RGB"), str(model_path))


def detail_mask(session: ort.InferenceSession, rgb: Image.Image, model_path: str) -> np.ndarray | None:
    name = model_name(model_path)
    if "matting" in name or "hr" in name:
        return None
    width, height = rgb.size
    long_side = max(width, height)
    if long_side < 320:
        return None
    scale = 2 if long_side <= 1600 else 1
    big = rgb.resize((width * scale, height * scale), Image.Resampling.LANCZOS) if scale != 1 else rgb
    bw, bh = big.size
    tile = 1024
    overlap = 192
    xs = tile_positions(bw, tile, overlap)
    ys = tile_positions(bh, tile, overlap)
    if len(xs) * len(ys) > 9:
        return None
    if len(xs) == 1 and len(ys) == 1 and scale == 1:
        return None
    if len(xs) == 1 and len(ys) == 1:
        pred = forward_mask(session, big, model_path)
    else:
        acc = np.zeros((bh, bw), np.float64)
        weight = np.zeros((bh, bw), np.float64)
        for y0 in ys:
            for x0 in xs:
                x1, y1 = min(bw, x0 + tile), min(bh, y0 + tile)
                pred = forward_mask(session, big.crop((x0, y0, x1, y1)), model_path)
                ph, pw = pred.shape
                wy = np.ones(ph, np.float64)
                wx = np.ones(pw, np.float64)
                if y0 > 0:
                    ramp = min(overlap, ph)
                    wy[:ramp] = np.linspace(0.0, 1.0, ramp, endpoint=False)
                if y1 < bh:
                    ramp = min(overlap, ph)
                    wy[-ramp:] = np.minimum(wy[-ramp:], np.linspace(1.0, 0.0, ramp, endpoint=False))
                if x0 > 0:
                    ramp = min(overlap, pw)
                    wx[:ramp] = np.linspace(0.0, 1.0, ramp, endpoint=False)
                if x1 < bw:
                    ramp = min(overlap, pw)
                    wx[-ramp:] = np.minimum(wx[-ramp:], np.linspace(1.0, 0.0, ramp, endpoint=False))
                local = wy[:, None] * wx[None, :]
                acc[y0:y1, x0:x1] += pred * local
                weight[y0:y1, x0:x1] += local
        pred = (acc / np.maximum(weight, 1e-6)).astype(np.float32)
    if pred.shape != (height, width):
        gray = Image.fromarray((np.clip(pred, 0.0, 1.0) * 255).astype(np.uint8), mode="L")
        gray = gray.resize((width, height), Image.Resampling.LANCZOS)
        pred = np.asarray(gray).astype(np.float32) / 255.0
    return np.clip(pred, 0.0, 1.0)


def mask_from_image(session: ort.InferenceSession, img: Image.Image, model_path: str) -> Image.Image:
    rgb = img.convert("RGB")
    base = forward_mask(session, rgb, model_path)
    detail = detail_mask(session, rgb, model_path)
    if detail is None:
        merged = refine_mask(rgb, base) if "matting" not in model_name(model_path) else base
    else:
        merged = np.maximum(base, detail)
    return Image.fromarray((np.clip(merged, 0.0, 1.0) * 255).astype(np.uint8), mode="L")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    Image.MAX_IMAGE_PIXELS = 25_000_000
    try:
        image = Image.open(args.input)
        image.load()
    except Exception:
        fail("无法读取原图")
    options = ort.SessionOptions()
    options.log_severity_level = 3
    options.inter_op_num_threads = 1
    if model_side(args.model) >= 2048:
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
    try:
        session = ort.InferenceSession(args.model, sess_options=options, providers=["CPUExecutionProvider"])
    except Exception:
        fail("抠图模型无法加载")
    mask = mask_from_image(session, image, args.model)
    try:
        mask.save(args.output, format="PNG")
    except Exception:
        fail("抠图结果无效")


if __name__ == "__main__":
    main()
