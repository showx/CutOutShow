"""Refine hand-selected translucent materials against a locally sampled backdrop."""

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


def _fraction(value):
    return type(value) in (int, float) and 0 <= value <= 1


def validate_material_regions(regions):
    if regions is None:
        return
    if not isinstance(regions, (list, tuple)) or len(regions) > 16:
        raise ValueError("最多可圈选 16 个半透明区")
    total = 0
    for region in regions:
        if not isinstance(region, dict) or not _fraction(region.get("strength", 1)):
            raise ValueError("半透明区强度必须在 0 到 1 之间")
        if region.get("kind", "material") not in ("material", "glow", "keep", "remove"):
            raise ValueError("圈选区域类型无效")
        points = region.get("points")
        if not isinstance(points, (list, tuple)) or not 3 <= len(points) <= 512:
            raise ValueError("每个半透明区需要 3 到 512 个轮廓点")
        total += len(points)
        if total > 4096:
            raise ValueError("半透明区轮廓点总数不能超过 4096")
        if not all(isinstance(p, dict) and _fraction(p.get("x")) and _fraction(p.get("y")) for p in points):
            raise ValueError("半透明区轮廓坐标无效")
        x, y = points[0]["x"], points[0]["y"]
        delta = [(p["x"] - x, p["y"] - y) for p in points]
        # Use the farthest vertex so repeated lasso samples cannot hide the area.
        dx, dy = max(delta, key=lambda d: d[0] ** 2 + d[1] ** 2)
        if not any(abs(dx * py - dy * px) > 1e-12 for px, py in delta):
            raise ValueError("半透明区需要圈出有面积的轮廓")


def _basis(x, y):
    return np.stack((np.ones_like(x), x, y, x * x, x * y, y * y), axis=-1)


def _sample_backdrop(source, matte, selected, box, allow_unmasked=False):
    """Fit a smooth studio background to nearby opaque source pixels removed by the matte."""
    x0, y0, x1, y1 = box
    pad = max(16, (x1 - x0) // 2, (y1 - y0) // 2)
    sample_box = (max(0, x0 - pad), max(0, y0 - pad),
                  min(source.width, x1 + pad), min(source.height, y1 + pad))
    left, top, right, bottom = sample_box
    w, h = right - left, bottom - top
    scale = min(1, 240 / max(w, h))
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    # Point samples retain fine texture. Averaging can make patterned scenery
    # look like a smooth backing plate when estimating the fit error.
    def sample(img):
        return np.asarray(img.resize(size, Image.Resampling.NEAREST, box=sample_box))
    rgb = sample(source)
    neighbors = (sample(selected) == 0) & (rgb[:, :, 3] == 255)
    clear = (sample(matte) <= 2) & neighbors
    # A manual image can still be fully opaque. In that case the surrounding
    # plate must pass the same smoothness and fit checks as a known backdrop.
    if allow_unmasked and np.count_nonzero(clear) < max(16, clear.size // 50):
        clear = neighbors
        if np.any(neighbors):
            middle = np.median(rgb[neighbors, :3], axis=0)
            uniform = neighbors & (np.max(np.abs(rgb[:, :, :3] - middle), axis=2) <= 6)
            # Tight selections next to a person may also contain clothing in
            # the sampling ring. A dominant flat studio color can be isolated.
            if np.count_nonzero(uniform) >= 0.65 * np.count_nonzero(neighbors):
                clear = uniform
    iy, ix = np.nonzero(clear)
    if len(ix) < max(16, clear.size // 50):
        return None
    design = _basis((ix + 0.5) * 2 / size[0] - 1, (iy + 0.5) * 2 / size[1] - 1)
    values = rgb[clear, :3]
    keep = np.ones(len(ix), dtype=bool)
    for _ in range(3):
        coef, _, rank, _ = np.linalg.lstsq(design[keep], values[keep], rcond=None)
        if rank < design.shape[1]:
            return None
        error = np.max(np.abs(design @ coef - values), axis=1)
        keep = error <= max(7, np.quantile(error, 0.85))
    if np.quantile(error, 0.85) > 16:
        return None
    # Never extrapolate far beyond colors observed around the selection.
    low, high = np.quantile(values[keep], [0.01, 0.99], axis=0)
    noise = float(np.quantile(error[keep], .85))
    return sample_box, coef.astype(np.float32), np.maximum(0, low - 8), np.minimum(255, high + 8), noise


def _glow_alpha(delta, bg, available, noise):
    # A small undershoot of a near-black channel (or overshoot of a near-white
    # one) should not turn a much stronger blue light into an opaque black dot.
    # Keep the exact channel range for clean low-intensity, single-sign detail.
    noise = min(8, noise) if noise >= .75 else 0
    weak = max(8, 3 * noise)
    stronger_light = np.max(delta, axis=2, keepdims=True) >= np.maximum(6, -2 * delta)
    stronger_dark = np.max(-delta, axis=2, keepdims=True) >= np.maximum(6, 2 * delta)
    near_noise = np.max(abs(delta), axis=2, keepdims=True) <= 2 * noise
    small_dark = (bg < 32) & (-delta <= weak) & (stronger_light | near_noise)
    small_light = (bg > 223) & (delta <= weak) & (stronger_dark | near_noise)
    down = -delta / np.where(small_dark, 255, np.maximum(bg, 1))
    up = delta / np.where(small_light, 255, np.maximum(255 - bg, 1))
    alpha = np.clip(np.maximum(down, up).max(axis=2), 0, available)
    if noise:
        peak = np.max(abs(delta), axis=2)
        alpha *= np.clip((peak - noise) / max(1, 2 * noise), 0, 1)
    return alpha


def _blend_pixels(base, color, alpha, weight):
    old = base[:, :, 3] / np.float32(255) * (1 - weight)
    refined = alpha * weight
    combined = old + refined
    premultiplied = base[:, :, :3] * old[:, :, None] + color * refined[:, :, None]
    result = np.empty_like(base)
    result[:, :, :3] = np.rint(np.clip(premultiplied / np.maximum(combined[:, :, None], 1e-8), 0, 255))
    result[:, :, 3] = np.rint(combined * 255)
    return np.where((weight > 0)[:, :, None], result, base)


def _material_pixels(source, base, backdrop, box, weight, kind):
    available = source[:, :, 3] / np.float32(255)
    if backdrop is None:
        if kind == "glow":
            # Soft PNG edges already carry straight color and coverage.
            return _blend_pixels(base, source[:, :, :3], available, weight * (available < 1))
        # On a flattened busy background (or a cutout with no background RGB)
        # only adjust the amount of material already present in the result.
        out = base.copy()
        out[:, :, 3] = np.rint(base[:, :, 3] * (1 - 0.5 * weight))
        return out
    (left, top, right, bottom), coef, low, high, noise = backdrop
    x0, y0, x1, y1 = box
    y, x = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    x = (x + 0.5 - left) * (2 / (right - left)) - 1
    y = (y + 0.5 - top) * (2 / (bottom - top)) - 1
    bg = np.clip(_basis(x, y) @ coef, low, high).astype(np.float32)
    delta = (source[:, :, :3] - bg) * available[:, :, None]
    signal = np.max(np.abs(delta), axis=2)
    # Recover visible emission from the source even where the model cut it
    # away. The color bound keeps material in gamut when unmixing the old RGB.
    if kind == "glow":
        # Minimum in-gamut opacity over the measured backing plate. A faint
        # light can retain saturated color at a correspondingly small alpha.
        alpha = _glow_alpha(delta, bg, available, noise)
        denominator = 1e-8
    else:
        bound = np.maximum(delta / np.maximum(255 - bg, 1), -delta / np.maximum(bg, 1)).max(axis=2)
        alpha = np.clip(np.maximum(bound, (signal - 10) / 92), 0, available)
        alpha *= np.clip((signal - 4) / 9, 0, 1)
        denominator = 0.025
    color = np.clip(bg + delta / np.maximum(alpha[:, :, None], denominator), 0, 255)
    if kind == "glow":
        alpha = np.where(available < 1, available, alpha)
        color = np.where((available < 1)[:, :, None], source[:, :, :3], color)
    return _blend_pixels(base, color, alpha, weight)


def refine_material_regions(source_rgba, result_rgba, regions, allow_unmasked_backdrop=False):
    """Return local refinements of the automatic matte; strongest overlapping lasso wins."""
    validate_material_regions(regions)
    if not regions:
        return result_rgba
    if source_rgba.size != result_rgba.size:
        raise ValueError("圈选半透明区需要与原图相同尺寸的抠图")
    width, height = source_rgba.size
    polygons = []
    for region in regions:
        strength = round(region.get("strength", 1) * 255)
        if strength:
            vertices = [(round(p["x"] * (width - 1)), round(p["y"] * (height - 1))) for p in region["points"]]
            kind = region.get("kind", "material")
            if kind in ("material", "glow"):
                polygons.append((vertices, strength, kind))
    if not polygons:
        return result_rgba
    source = source_rgba.convert("RGBA") if source_rgba.mode != "RGBA" else source_rgba
    base = result_rgba.convert("RGBA") if result_rgba.mode != "RGBA" else result_rgba
    output = base.copy()
    matte = base.getchannel("A")
    selected = Image.new("L", base.size)
    draw = ImageDraw.Draw(selected)
    for vertices, _, _ in polygons:
        draw.polygon(vertices, fill=255)
    applied = Image.new("L", base.size)
    for vertices, strength, kind in polygons:
        xs, ys = zip(*vertices)
        # Include a zero border for feathering; even at the canvas edge the
        # lasso cannot modify neighboring pixels outside the marked region.
        x0, y0, x1, y1 = max(0, min(xs) - 1), max(0, min(ys) - 1), min(width, max(xs) + 2), min(height, max(ys) + 2)
        shape = Image.new("L", (x1 - x0, y1 - y0))
        ImageDraw.Draw(shape).polygon([(x - x0, y - y0) for x, y in vertices], fill=255)
        radius = min(8, min(shape.size) / 60)
        inner = shape.filter(ImageFilter.GaussianBlur(radius)).point(
            lambda value: round(strength * max(0, 2 * value / 255 - 1)))
        backdrop = _sample_backdrop(source, matte, selected, (x0, y0, x1, y1), allow_unmasked_backdrop)
        step = max(1, 131072 // shape.width)
        for y in range(y0, y1, step):
            bottom = min(y1, y + step)
            box = (x0, y, x1, bottom)
            local = (0, y - y0, shape.width, bottom - y0)
            weight = np.asarray(inner.crop(local))
            active = (np.asarray(shape.crop(local)) != 0) & (weight > 0) & (weight >= np.asarray(applied.crop(box)))
            pixels_source = np.asarray(source.crop(box))
            if backdrop is None and kind == "glow":
                active &= pixels_source[:, :, 3] < 255
            if not np.any(active):
                continue
            pixels = _material_pixels(pixels_source, np.asarray(base.crop(box)),
                                      backdrop, box, weight / np.float32(255), kind)
            mask = Image.fromarray(active.astype(np.uint8) * 255)
            output.paste(Image.fromarray(pixels), box, mask)
            applied.paste(Image.fromarray(weight), box, mask)
    return output
