"""Conservative automatic screen and matte edge refinement on the original pixel grid."""

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from wand import connected_mask, refine_wand_edge, similar_colors


def auto_chroma_cutout(source_rgba):
    """Key only a dominant, uniform, saturated plate supported by the frame edges."""
    source = source_rgba
    if source.getchannel("A").getextrema()[0] < 255 or min(source.size) < 3:
        return None
    preview = source.copy() if max(source.size) <= 480 else source.resize(
        tuple(max(1, round(n * 480 / max(source.size))) for n in source.size), Image.Resampling.BOX
    )
    rgb = np.asarray(preview, dtype=np.int16)[:, :, :3]
    sides = (rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1])
    rim = np.concatenate(sides)
    color = np.rint(np.median(rim, axis=0)).astype(int)
    if np.ptp(color) < 90 or max(color) < 125:
        return None
    error = np.max(np.abs(rim - color), axis=1)
    # Reject sky, foliage and colored studio gradients. A cropped subject may
    # touch one side, as long as the screen is also common in the interior.
    if np.mean(error <= 18) < .82 or sum(np.mean(np.max(abs(side - color), axis=1) <= 18) > .55 for side in sides) < 3:
        return None
    tolerance = np.clip(3 * np.percentile(error[error <= 18], 90) + 9, 12, 45) / 255
    distance = np.max(abs(rgb - color), axis=2)
    if np.mean(distance <= tolerance * 255) < .35 or np.mean(distance > 52) < .008:
        return None
    candidates = similar_colors(source, color, tolerance)
    seeds = Image.new("L", source.size)
    ImageDraw.Draw(seeds).rectangle((0, 0, source.width - 1, source.height - 1), outline=1)
    removed = connected_mask(candidates, seeds)
    if removed.getbbox() is None:
        return None
    result = source.copy()
    result.paste((0, 0, 0, 0), mask=removed)
    # The edge unmixing routine samples an actual source pixel. Locate the
    # most representative rim pixel at source resolution, rather than a corner.
    top = np.asarray(source.crop((0, 0, source.width, 1)))[0, :, :3]
    bottom = np.asarray(source.crop((0, source.height - 1, source.width, source.height)))[0, :, :3]
    index = int(np.argmin(np.max(abs(np.concatenate((top, bottom)) - color), axis=1)))
    point = {"x": (index % source.width) / (source.width - 1), "y": float(index >= source.width)}
    refine_wand_edge(source, result, removed, {"points": [point], "tolerance": tolerance})
    return result


def _local_samples(rgb, alpha, x, y, distances):
    """Compare the pixel to several trusted samples on both sides of the matte."""
    count = len(x)
    observed = rgb[y, x].astype(np.int16)
    foreground = np.full(count, 300, np.int16)
    background = np.full(count, 300, np.int16)
    second_bg = background.copy()
    nearest_fg = np.full(count, 1000, np.int16)
    fg_color, bg_color = np.zeros((count, 3), np.float32), np.zeros((count, 3), np.float32)
    fg_count, bg_count = np.zeros(count, np.int16), np.zeros(count, np.int16)
    bg_sq = np.zeros(count, np.float32)
    for radius in distances:
        for dx, dy in ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)):
            sx, sy = x + radius * dx, y + radius * dy
            ok = (sx >= 0) & (sx < rgb.shape[1]) & (sy >= 0) & (sy < rgb.shape[0])
            sx = np.clip(sx, 0, rgb.shape[1] - 1)
            sy = np.clip(sy, 0, rgb.shape[0] - 1)
            sample = rgb[sy, sx].astype(np.int16)
            difference = np.max(abs(observed - sample), axis=1)
            coverage = alpha[sy, sx]
            fg = ok & (coverage >= 239)
            bg = ok & (coverage <= 2)
            foreground = np.minimum(foreground, np.where(fg, difference, 300))
            nearest_fg[fg] = np.minimum(nearest_fg[fg], radius)
            diff_bg = np.where(bg, difference, 300)
            second_bg = np.minimum(second_bg, np.maximum(background, diff_bg))
            background = np.minimum(background, diff_bg)
            fg_color += sample * fg[:, None]
            bg_color += sample * bg[:, None]
            bg_sq += np.sum(sample.astype(np.float32) ** 2, axis=1) * bg
            fg_count += fg
            bg_count += bg
    fg_color /= np.maximum(fg_count[:, None], 1)
    bg_color /= np.maximum(bg_count[:, None], 1)
    bg_sd = np.sqrt(np.maximum(bg_sq / np.maximum(bg_count, 1) - (bg_color ** 2).sum(axis=1), 0) / 3)
    return foreground, second_bg, nearest_fg, fg_color, bg_color, bg_sd, fg_count, bg_count


def _hard_contours(alpha, original):
    """Locate long, single-sided coverage steps; exclude diffuse edges and fine strands."""
    scale = min(1, 1000 / max(alpha.size))
    size = tuple(max(1, round(n * scale)) for n in alpha.size)
    field = np.asarray(alpha.resize(size, Image.Resampling.BILINEAR), dtype=np.float32)
    pad = np.pad(field, 1, mode="edge")
    dx = (pad[1:-1, 2:] - pad[1:-1, :-2]) * .5
    dy = (pad[2:, 1:-1] - pad[:-2, 1:-1]) * .5
    amplitude = np.hypot(dx, dy)

    def local_mean(plane):
        image = Image.fromarray(np.rint(plane).clip(0, 255).astype(np.uint8))
        return np.asarray(image.filter(ImageFilter.GaussianBlur(2)), dtype=np.float32)

    direction = np.hypot(local_mean(dx + 128) - 128, local_mean(dy + 128) - 128)
    coherence = direction / np.maximum(local_mean(amplitude), 1)
    strong = np.clip((amplitude - 38) / 36, 0, 1) * np.clip((coherence - .65) / .25, 0, 1)
    marks = Image.fromarray(np.rint(255 * strong).astype(np.uint8))
    # Spread confidence into the narrow uncertain band next to each contour.
    # Uniform semi-transparent areas contain no seeds of their own.
    neighborhood = ImageFilter.BoxBlur(max(4, .013 * min(size)))
    contours = marks.filter(neighborhood).point(lambda level: min(255, 24 * level))
    photo = original.resize(size, Image.Resampling.BILINEAR)
    residual = np.max(np.abs(np.asarray(photo, dtype=np.int16) -
                             np.asarray(photo.filter(ImageFilter.GaussianBlur(1.3)))), axis=2)
    clear = field < 25
    # Look beyond the predicted contour for repeating background surface
    # detail (e.g. rocks). Only a measured, textured backing plate licenses
    # stronger rejection, even when its shadows resemble the subject.
    energy = Image.fromarray(np.minimum(residual * 7, 255).astype(np.uint8) * clear)
    count = Image.fromarray(clear.astype(np.uint8) * 255).filter(neighborhood)
    mean = np.asarray(energy.filter(neighborhood)) / np.maximum(np.asarray(count) / 255, .1)
    texture = Image.fromarray(np.rint(255 * np.clip((mean - 10) / 35, 0, 1)).astype(np.uint8))
    return Image.merge("RGB", (contours, texture, count))


def _strand_support(alpha, x, y, old, radius):
    """Protect slender strands whose soft opacity continues along their axis."""
    strand = np.zeros(len(x), dtype=bool)
    for dx, dy in ((1, 0), (1, 1), (0, 1), (1, -1)):
        def sample(dx, dy):
            return alpha[np.clip(y + dy, 0, alpha.shape[0] - 1),
                         np.clip(x + dx, 0, alpha.shape[1] - 1)]
        along = np.minimum(sample(3 * radius * dx, 3 * radius * dy),
                           sample(-3 * radius * dx, -3 * radius * dy))
        across = np.maximum(sample(-2 * radius * dy, 2 * radius * dx),
                            sample(2 * radius * dy, -2 * radius * dx))
        strand |= (along > .68 * old) & (across < .5 * old)
    return strand


def refine_auto_edges(source_rgba, base_rgba):
    """Suppress backdrop echoes near hard contours; refine fine edges on quiet plates."""
    if source_rgba.size != base_rgba.size:
        raise ValueError("原图和初始蒙版尺寸不同")
    alpha = base_rgba.getchannel("A")
    low, high = alpha.getextrema()
    if source_rgba.getchannel("A").getextrema()[0] < 255 or low > 2 or high < 239:
        return base_rgba
    width, height = source_rgba.size
    radius = max(1, min(3, round(min(width, height) / 1100)))
    distances = [r * radius for r in (1, 3, 6, 12, 23)]
    margin = distances[-1]
    result = base_rgba.copy()
    original = source_rgba.convert("RGB")
    hard_edges = _hard_contours(alpha, original)
    # Wide, uniformly translucent regions have neither calibration side.
    # Limit full-resolution color sampling to neighborhoods of solid material.
    coarse = tuple(max(1, (n + 7) // 8) for n in alpha.size)
    solid = alpha.point([0] * 239 + [255] * 17).resize(coarse, Image.Resampling.BOX)
    influence = solid.filter(ImageFilter.MaxFilter(2 * ((margin + 15) // 8) + 1))
    step = max(1, 131072 // width)
    for top in range(0, height, step):
        bottom = min(top + step, height)
        patch = (0, max(0, top - margin), width, min(height, bottom + margin))
        a = np.asarray(alpha.crop(patch))
        local_top = top - patch[1]
        central = a[local_top:local_top+bottom-top]
        nearby = influence.resize((width, bottom - top), Image.Resampling.BILINEAR,
                                  box=(0, top * influence.height / height, influence.width,
                                       bottom * influence.height / height))
        y, x = np.nonzero((central > 0) & (central < 226) & (np.asarray(nearby) > 0))
        if not len(x):
            continue
        rgb = np.asarray(original.crop(patch))
        sy = y + local_top
        fg_error, bg_error, nearest, fg, bg, spread, fg_count, bg_count = _local_samples(rgb, a, x, sy, distances)
        observed = rgb[sy, x].astype(np.float32)
        old = central[y, x].astype(np.float32)
        # Far enough from the solid transition, repeated samples of the same
        # backdrop color outweigh a weak model prediction. A nearby foreground
        # of a similar color, or lack of a trusted sample, cancels the edit.
        reject = (np.clip((fg_error - bg_error - 5) / 16, 0, 1) *
                  np.clip((20 - bg_error) / 14, 0, 1) *
                  np.clip((nearest - radius) / (2 * radius), 0, 1) *
                  np.clip((210 - old) / 60, 0, 1))
        axis = fg - bg
        displacement = observed - bg
        t = np.clip((axis * displacement).sum(axis=1) / np.maximum((axis * axis).sum(axis=1), 1), 0, 1)
        contrast = np.max(abs(axis), axis=1)
        residual = np.max(abs(displacement - t[:, None] * axis), axis=1)
        # On a quiet backdrop real fine hair and blurred edges follow a
        # measurable foreground/background color mixture. Respect that
        # evidence instead of thinning every low-opacity pixel.
        line_fit = (np.clip((17 - spread) / 10, 0, 1) *
                    np.clip((contrast - 30) / 40, 0, 1) *
                    np.clip(1 - residual / (5 + .12 * contrast), 0, 1))
        supported = (fg_count >= 2) & (bg_count >= 4)
        evidence = np.asarray(hard_edges.resize((width, bottom - top), Image.Resampling.BILINEAR,
                          box=(0, top * hard_edges.height / height, hard_edges.width,
                               bottom * hard_edges.height / height)))[y, x] / 255
        hard, texture, clear_fraction = evidence.T
        # Texture scattered beyond a strong contour (stone, masonry, shadows)
        # can fit the foreground color by chance. Require repeated backing
        # samples and measurable texture, and keep the anti-aliased contour.
        textured = np.clip((spread - 3) / 9, 0, 1)
        dust = (hard * textured * np.clip((nearest - 2 * radius) / (3 * radius), 0, 1) *
                np.clip((132 - old) / 48, 0, 1) * np.clip((bg_count - 2) / 5, 0, 1) *
                np.clip((16 + 1.7 * spread - bg_error) / 13, 0, 1))
        mottled = (hard * texture * np.clip((clear_fraction - .1) / .25, 0, 1) *
                   np.clip((nearest - 2 * radius) / (2 * radius), 0, 1) *
                   np.clip((158 - old) / 48, 0, 1))
        dust = np.maximum(dust, .9 * mottled)
        reject = np.maximum(reject * supported * np.clip((spread - 2) / 6, 0, 1), dust)
        reject *= 1 - line_fit * np.clip(t * 18, 0, 1)
        reject[_strand_support(a, x, sy, old, radius)] = 0
        new = old * (1 - reject)
        lift = .5 * line_fit * supported * np.clip((.96 - t) / .25, 0, 1)
        new += lift * np.clip(255 * t - old, 0, 46)
        new = np.rint(new).clip(0, 255).astype(np.uint8)
        pixels = np.array(base_rgba.crop((0, top, width, bottom)))
        # On an under-covered strand recover straight RGB at the new opacity.
        added = new > old
        if np.any(added):
            corrected = np.clip(bg[added] + displacement[added] / np.maximum(new[added, None] / 255, .04), 0, 255)
            current = pixels[y[added], x[added], :3]
            weight = line_fit[added, None]
            pixels[y[added], x[added], :3] = np.rint(current + (corrected - current) * weight).astype(np.uint8)
        pixels[y, x, 3] = new
        pixels[y[new == 0], x[new == 0]] = 0
        result.paste(Image.fromarray(pixels), (0, top))
    return result
