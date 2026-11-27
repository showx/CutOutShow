"""Original-resolution manual path, alpha-brush and local hair refinements."""

import math

import numpy as np
from PIL import Image, ImageDraw

from material import _fraction, refine_material_regions


def validate_strokes(strokes):
    if not isinstance(strokes, (list, tuple)) or len(strokes) > 128:
        raise ValueError("修补笔画格式无效")
    total = 0
    for stroke in strokes:
        if not isinstance(stroke, dict):
            raise ValueError("修补笔画格式无效")
        tool = stroke.get("tool", "brush")
        if tool not in ("brush", "wand", "hair", "background-erase", "quick") or not isinstance(
            stroke.get("erase", False), bool
        ):
            raise ValueError("修补工具无效")
        points = stroke.get("points")
        if (
            not isinstance(points, list)
            or not points
            or not all(
                isinstance(p, dict) and _fraction(p.get("x")) and _fraction(p.get("y")) for p in points
            )
        ):
            raise ValueError("笔画坐标无效")
        total += len(points)
        if total > 8192:
            raise ValueError("修补笔画过多，请撤销部分笔画")
        if tool == "wand" and (len(points) != 1 or not stroke.get("erase")):
            raise ValueError("魔棒擦除每次需要一个取样点")
        if tool == "background-erase" and not stroke.get("erase"):
            raise ValueError("背景橡皮擦只能擦除")
        width = stroke.get("width")
        if not _fraction(width) or width <= 0:
            raise ValueError("笔刷大小无效")
        if any(
            not _fraction(stroke.get(key, default))
            for key, default in (("opacity", 1), ("hardness", 1), ("tolerance", 0.08))
        ):
            raise ValueError("笔画不透明度、硬度或容差无效")


def _points(size, points):
    return [(round(p["x"] * (size[0] - 1)), round(p["y"] * (size[1] - 1))) for p in points]


def _bounds(size, vertices, pad):
    xs, ys = zip(*vertices)
    return (
        max(0, min(xs) - pad),
        max(0, min(ys) - pad),
        min(size[0], max(xs) + pad + 1),
        min(size[1], max(ys) + pad + 1),
    )


def _brush(size, stroke):
    points = _points(size, stroke["points"])
    diameter = max(1, round(stroke["width"] * min(size)))
    box = _bounds(size, points, (diameter + 1) // 2)
    left, top, right, bottom = box
    points = [(x - left, y - top) for x, y in points]
    mask = Image.new("L", (right - left, bottom - top))
    draw = ImageDraw.Draw(mask)
    hardness = stroke.get("hardness", 1)
    soft_radius = (1 - hardness) * diameter / 2
    levels = max(1, min(128, math.ceil(soft_radius)))
    for step in range(levels):
        fraction = (step + 1) / levels
        width = max(1, round(diameter - 2 * soft_radius * step / levels))
        ink = round(255 * stroke.get("opacity", 1) * fraction * fraction * (3 - 2 * fraction))
        if len(points) > 1:
            draw.line(points, fill=ink, width=width, joint="curve")
        before, after = (width - 1) // 2, width // 2
        for x, y in (points[0], points[-1]):
            if width == 1:
                draw.point((x, y), fill=ink)
            else:
                draw.ellipse((x - before, y - before, x + after, y + after), fill=ink)
    return box, mask


def _mix(base, rgb, alpha, weight):
    """Interpolate straight RGBA in premultiplied space, retaining low-alpha precision."""
    before = base[:, :, 3] * (1 - weight)
    added = alpha * weight
    total = before + added
    color = base[:, :, :3] * before[:, :, None] + rgb * added[:, :, None]
    out = np.empty_like(base)
    out[:, :, :3] = np.rint(np.clip(color / np.maximum(total[:, :, None], 1e-8), 0, 255))
    out[:, :, 3] = np.rint(total)
    out[out[:, :, 3] == 0] = 0
    out[weight == 0] = base[weight == 0]
    return out


def _hair_reference(source, result, box, diameter):
    """Interpolate local FG/BG and dispersion from the two sides of the marked edge."""
    x0, y0, x1, y1 = box
    radius = max(12, min(200, int(diameter * 0.8)))
    pad_box = (
        max(0, x0 - radius),
        max(0, y0 - radius),
        min(source.width, x1 + radius),
        min(source.height, y1 + radius),
    )
    left, top, right, bottom = pad_box
    # Bound both the preview and the reference grid for large brushes/long traces.
    scale = min(1, 1024 / max(right - left, bottom - top))
    size = (
        max(1, round((right - left) * scale)),
        max(1, round((bottom - top) * scale)),
    )
    photo = np.asarray(source.resize(size, Image.Resampling.NEAREST, box=pad_box))
    matte = np.asarray(result.getchannel("A").resize(size, Image.Resampling.NEAREST, box=pad_box))
    stride = max(8, radius // 2, math.ceil(max(x1 - x0, y1 - y0) / 80))
    cols, rows = (
        max(1, math.ceil((x1 - x0) / stride)),
        max(1, math.ceil((y1 - y0) / stride)),
    )
    grid = np.zeros((rows, cols, 9), dtype=np.uint8)
    for j in range(rows):
        for i in range(cols):
            x = x0 + (i + 0.5) * (x1 - x0) / cols
            y = y0 + (j + 0.5) * (y1 - y0) / rows
            sx, sy = (
                (x - left) * size[0] / (right - left),
                (y - top) * size[1] / (bottom - top),
            )
            r = max(2, radius * scale)
            window = np.s_[
                max(0, int(sy - r)) : min(size[1], int(sy + r) + 1),
                max(0, int(sx - r)) : min(size[0], int(sx + r) + 1),
            ]
            samples = photo[window]
            a = matte[window]
            fg = samples[(a >= 240) & (samples[:, :, 3] >= 248), :3]
            bg = samples[(a <= 8) & (samples[:, :, 3] >= 248), :3]
            if min(len(fg), len(bg)) < max(4, a.size // 100):
                continue
            front = np.median(fg, axis=0)
            back = np.median(bg, axis=0)
            noise = np.median(abs(fg - front), axis=0) + np.median(abs(bg - back), axis=0)
            sep = abs(front - back)
            # Prefer a well separated, quiet channel. The consistency of the
            # other channels is checked later against the resulting estimate.
            score = np.clip((sep - 10 - 2 * noise) / (24 + 3 * noise), 0, 1)
            best = int(np.argmax(sep / (8 + noise)))
            grid[j, i, :3] = front
            grid[j, i, 3:6] = back
            grid[j, i, 6 + best] = round(255 * score[best])
    support = np.max(grid[:, :, 6:], axis=2)
    references = []
    for i in (0, 3):
        # PIL interpolates RGBA in premultiplied space. Missing cells then
        # reduce confidence without pulling the local background towards black.
        reference = Image.fromarray(grid[:, :, i : i + 3])
        reference.putalpha(Image.fromarray(support))
        references.append(reference)
    return references[0], references[1], Image.fromarray(grid[:, :, 6:])


def _hair_pixels(src, cur, refs, full_size, local, weight):
    width, height = full_size
    x0, y0, x1, y1 = local
    size = (x1 - x0, y1 - y0)

    def sample(ref):
        box = (
            x0 * ref.width / width,
            y0 * ref.height / height,
            x1 * ref.width / width,
            y1 * ref.height / height,
        )
        scaled = ref.resize(size, Image.Resampling.BILINEAR, box=box)
        return np.asarray(scaled, dtype=np.float32)[:, :, :3]

    fg, bg, confidence = (sample(ref) for ref in refs)
    axis = fg - bg
    observed = src[:, :, :3] - bg
    direction = np.where(abs(axis) > 5, axis, 1)
    channel_weights = confidence * (abs(axis) > 5)
    trust = channel_weights.sum(axis=2)
    alpha = np.clip(
        (channel_weights * observed / direction).sum(axis=2) / np.maximum(trust, 1),
        0,
        1,
    )
    mismatch = np.max(abs(observed - alpha[:, :, None] * axis), axis=2)
    allowed = 5 + 0.15 * np.max(abs(axis), axis=2)
    weight *= (trust / 255) / (1 + (mismatch / allowed) ** 2)
    # A source PNG with a soft edge already has straight foreground colors.
    # Fully transparent input never gains coverage.
    rgba_alpha = src[:, :, 3].astype(np.float32)
    target = alpha * rgba_alpha
    corrected = np.clip(bg + observed / np.maximum(alpha[:, :, None], 0.06), 0, 255)
    rgb = np.where((rgba_alpha >= 250)[:, :, None], corrected, src[:, :, :3])
    return _mix(cur, rgb, target, np.clip(weight, 0, 1))


def _paint(source, result, box, mask, action, refs=None):
    left, top, right, bottom = box
    for y in range(top, bottom, max(1, 131072 // mask.width)):
        end = min(bottom, y + max(1, 131072 // mask.width))
        local = (0, y - top, mask.width, end - top)
        weight_bytes = np.asarray(mask.crop(local))
        if not np.any(weight_bytes):
            continue
        weight = weight_bytes.astype(np.float32) / 255
        strip = (left, y, right, end)
        cur = np.asarray(result.crop(strip))
        if action == "remove":
            out = cur.copy()
            out[:, :, 3] = np.rint(cur[:, :, 3] * (1 - weight))
            out[out[:, :, 3] == 0] = 0
        else:
            src = np.asarray(source.crop(strip))
            if action == "hair":
                out = _hair_pixels(src, cur, refs, mask.size, local, weight)
            else:
                # A recovered portrait can already have more coverage than a
                # damaged source PNG. Keeping it must never erase that repair.
                keep = src[:, :, 3] >= cur[:, :, 3]
                rgb = np.where(keep[:, :, None], src[:, :, :3], cur[:, :, :3])
                out = _mix(cur, rgb, np.maximum(src[:, :, 3], cur[:, :, 3]), weight)
        # Preserve arbitrary hidden RGB outside the actual mask.
        out[weight_bytes == 0] = cur[weight_bytes == 0]
        result.paste(Image.fromarray(out), (left, y))


def _path(size, region):
    points = _points(size, region["points"])
    box = _bounds(size, points, 1)
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    # Supersample in strips for anti-aliased edges without a full-size 4× canvas.
    mask = Image.new("L", (w, h))
    ink = round(255 * region.get("strength", 1))
    step = max(1, 262144 // w)
    for y in range(0, h, step):
        rows = min(step, h - y)
        slab = Image.new("L", (w * 4, rows * 4))
        ImageDraw.Draw(slab).polygon(
            [((x - x0) * 4 + 2, (v - y0 - y) * 4 + 2) for x, v in points], fill=ink
        )
        mask.paste(slab.resize((w, rows), Image.Resampling.BOX), (0, y))
    return box, mask


def apply_mask_tools(source, base, regions, strokes, manual=False):
    if not regions and not strokes:
        return base
    regions = regions or []
    # A positive manual selection isolates its contents. Without one, the
    # manual canvas starts from the supplied image, ready for subtraction.
    isolate = manual and (
        any(r.get("kind") == "keep" and r.get("strength", 1) > 0 for r in regions)
        or any(s.get("tool") == "quick" and not s.get("erase") and s.get("opacity", 1) > 0
               for s in strokes)
    )
    result = Image.new("RGBA", source.size) if isolate else base.copy()
    materials = []
    for region in regions:
        kind = region.get("kind", "material")
        if kind in ("keep", "remove"):
            box, mask = _path(source.size, region)
            _paint(source, result, box, mask, kind)
        else:
            materials.append(region)
    if materials:
        result = refine_material_regions(source, result, materials, allow_unmasked_backdrop=manual)
    for stroke in strokes:
        if stroke.get("opacity", 1) == 0:
            continue
        tool = stroke.get("tool", "brush")
        if tool == "wand":
            from wand import refine_wand_edge, wand_mask

            mask = wand_mask(source, stroke["points"][0], stroke.get("tolerance", 0.08))
            box = mask.getbbox()
            if box:
                amount = stroke.get("opacity", 1)
                _paint(
                    source,
                    result,
                    box,
                    mask.crop(box).point([round(v * amount) for v in range(256)]),
                    "remove",
                )
                refine_wand_edge(source, result, mask, stroke)
            continue
        box, mask = _brush(source.size, stroke)
        if tool in ("background-erase", "quick"):
            from selection import color_brush_mask

            mask = color_brush_mask(source, box, mask, _points(source.size, stroke["points"]), stroke)
        action = "hair" if tool == "hair" else "remove" if stroke.get("erase") else "keep"
        refs = (
            _hair_reference(source, result, box, stroke["width"] * min(source.size))
            if action == "hair"
            else None
        )
        _paint(source, result, box, mask, action, refs)
    return result
