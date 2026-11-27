"""Select the connected background that matches a clicked source color."""

import re

import numpy as np
from PIL import Image, ImageChops


_RUN = re.compile(b"\x01+")


def wand_mask(source_rgba, point, tolerance=0.08):
    width, height = source_rgba.size
    x = round(point["x"] * (width - 1))
    y = round(point["y"] * (height - 1))
    sample = source_rgba.getpixel((x, y))
    if sample[3] == 0:
        return Image.new("L", source_rgba.size)
    eligible = similar_colors(source_rgba, sample, tolerance)
    return connected_mask(eligible, (y * width + x,))


def similar_colors(source_rgba, sample, tolerance):
    # Compare to the clicked color on every row. Comparing to the last
    # visited pixel instead could creep across a gradient into the subject.
    distance = round(tolerance * 255)
    eligible = source_rgba.getchannel("A").point([0] + [1] * 255)
    for channel, seed in zip(("R", "G", "B"), sample):
        table = [int(abs(value - seed) <= distance) for value in range(256)]
        eligible = ImageChops.darker(eligible, source_rgba.getchannel(channel).point(table))
    return eligible


def connected_mask(eligible, seeds):
    """Select four-connected candidate runs reached from the supplied seeds."""
    width = eligible.width
    pixels = bytearray(eligible.tobytes())
    if isinstance(seeds, Image.Image):
        # Every centerline pixel can start a selection. One seed per eligible
        # horizontal run is sufficient, even on a very densely traced stroke.
        touched = ImageChops.darker(eligible, seeds).tobytes()
        seeds = (run.start() for row in range(0, len(touched), width)
                 for run in _RUN.finditer(touched, row, row + width))
    for seed in seeds:
        if pixels[seed] != 1:
            continue
        pending = [seed]
        while pending:
            at = pending.pop()
            if pixels[at] != 1:
                continue
            row = at - at % width
            left = pixels.rfind(b"\x00", row, at)
            left = row if left == -1 else left + 1
            right = pixels.find(b"\x00", at + 1, row + width)
            right = row + width if right == -1 else right
            pixels[left:right] = b"\x02" * (right - left)
            for offset in (-width, width):
                if 0 <= row + offset < len(pixels):
                    pending.extend(m.start() for m in _RUN.finditer(pixels, left + offset, right + offset))
    marked = Image.frombuffer("L", eligible.size, pixels, "raw", "L", 0, 1)
    return marked.point([0, 0, 255] + [0] * 253)


def refine_wand_edge(source, result, selected, stroke):
    """Unmix chroma-key spill just outside a connected selection, in place."""
    width, height = source.size
    point = stroke["points"][0]
    seed = (round(point["x"] * (width - 1)), round(point["y"] * (height - 1)))
    bg = np.asarray(source.getpixel(seed)[:3], dtype=np.float32)
    if bg.max() - bg.min() < 70:
        return
    key = int(np.argmax(bg))
    others = [i for i in range(3) if i != key]
    has_key_color = bg[key] - max(bg[others]) >= 70
    tolerance = round(stroke.get("tolerance", 0.08) * 255)
    opacity = stroke.get("opacity", 1)
    step = max(1, 131072 // width)
    for top in range(0, height, step):
        bottom = min(height, top + step)
        rows = bottom - top
        area = (0, max(0, top - 2), width, min(height, bottom + 2))
        rim = np.pad(np.asarray(selected.crop(area)) != 0,
                     ((max(0, 2 - top), max(0, bottom + 2 - height)), (2, 2)), mode="edge")
        nx = np.zeros((rows, width), dtype=np.int16)
        ny = np.zeros_like(nx)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                       (1, 1), (-1, -1), (1, -1), (-1, 1),
                       (2, 0), (-2, 0), (0, 2), (0, -2)):
            marked = rim[2+dy:2+dy+rows, 2+dx:2+dx+width]
            nx -= dx * marked
            ny -= dy * marked
        ys, xs = np.nonzero((~rim[2:2+rows, 2:2+width]) & ((nx != 0) | (ny != 0)))
        if len(xs) == 0:
            continue
        start = max(0, top - 5)
        photo = np.asarray(source.crop((0, start, width, min(height, bottom + 5))))
        yy = ys + top - start
        samples = photo[yy, xs]
        observed = samples[:, :3].astype(np.float32) - bg
        # Never modify an already transparent edge or disconnected patches of the seed color.
        eligible = (samples[:, 3] == 255) & (np.max(abs(observed), axis=1) > tolerance)
        norm = np.hypot(nx[ys, xs], ny[ys, xs])
        ux, uy = nx[ys, xs] / norm, ny[ys, xs] / norm
        best_error = np.full(len(xs), np.inf)
        coverage = np.ones(len(xs), dtype=np.float32)
        chroma_coverage = np.ones_like(coverage)
        for reach in (2, 3, 5):
            rx = np.clip(xs + np.rint(reach * ux).astype(int), 0, width - 1)
            ry = np.clip(yy + np.rint(reach * uy).astype(int), 0, photo.shape[0] - 1)
            ref = photo[ry, rx]
            axis = ref[:, :3].astype(np.float32) - bg
            strength = np.max(abs(axis), axis=1)
            alpha = (observed * axis).sum(axis=1) / np.maximum((axis * axis).sum(axis=1), 1)
            error = np.max(abs(observed - alpha[:, None] * axis), axis=1)
            # Use the nearest convincing foreground along the edge normal. If no
            # sample explains the observed mixture, leave that material alone.
            good = (eligible & (ref[:, 3] == 255) & (strength >= 65) &
                    (alpha > .03) & (alpha < .98) & (error <= 6 + .06 * strength) &
                    (error < best_error))
            coverage[good] = alpha[good]
            best_error[good] = error[good]
            if has_key_color:
                # Fine dark outlines often have no single foreground sample of
                # the right brightness. Key-channel excess survives that change
                # in brightness. Only use it when the nearby interior is neutral
                # or a different hue; a green sleeve can have a real green edge.
                rival = np.take(others, np.argmax(ref[:, others], axis=1))
                idx = np.arange(len(ref))
                plate_chroma = bg[key] - bg[rival]
                ref_chroma = axis[:, key] - axis[idx, rival] + plate_chroma
                seen_chroma = observed[:, key] - observed[idx, rival] + plate_chroma
                dekey = ((plate_chroma - seen_chroma) /
                         np.maximum(plate_chroma - ref_chroma, 1))
                spill = (eligible & (ref[:, 3] == 255) & (ref_chroma < 20) &
                         (seen_chroma > max(12, .06 * bg[key])) &
                         (seen_chroma > ref_chroma + 10) & (dekey > .02) & (dekey < .98) &
                         (chroma_coverage == 1))
                chroma_coverage[spill] = dekey[spill]
        coverage = np.minimum(coverage, chroma_coverage)
        valid = coverage < 1
        if not np.any(valid):
            continue
        ys, xs = ys[valid], xs[valid]
        a = coverage[valid]
        recovered = np.clip(bg + observed[valid] / a[:, None], 0, 255)
        pixels = np.array(result.crop((0, top, width, bottom)))
        current = pixels[ys, xs].astype(np.float32)
        # Cap previous brush coverage. Blend the edit in premultiplied space
        # so a low-opacity wand operation also retains its intended color.
        old = current[:, 3] * (1 - opacity)
        added = np.minimum(current[:, 3], 255 * a) * opacity
        total = old + added
        rgb = (current[:, :3] * old[:, None] + recovered * added[:, None]) / np.maximum(total[:, None], 1e-8)
        pixels[ys, xs, :3] = np.rint(rgb).clip(0, 255).astype(np.uint8)
        pixels[ys, xs, 3] = np.rint(total).astype(np.uint8)
        result.paste(Image.fromarray(pixels), (0, top))
