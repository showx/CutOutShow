"""Find supported translucent folds near the matte boundary on a smooth backing plate."""

import numpy as np
from PIL import Image, ImageFilter

from material import _basis, _blend_pixels, _sample_backdrop
from wand import connected_mask


def _coverage(mask, radius):
    image = Image.fromarray(np.rint(np.clip(mask, 0, 1) * 255).astype(np.uint8))
    return np.asarray(image.filter(ImageFilter.BoxBlur(radius)), dtype=np.float32) / 255


def _plate_pixels(fit, size, first, end):
    _, coef, low, high, _ = fit
    width, height = size
    y, x = np.mgrid[first:end, :width].astype(np.float32)
    return np.clip(_basis((x + .5) * 2 / width - 1, (y + .5) * 2 / height - 1) @ coef, low, high)


def _light_fold(rgb, plate):
    delta = rgb - plate
    signal = delta.max(axis=2)
    # In pale veils all channels move towards a light foreground as the fold
    # thickens. A saturated subject color or a dark edge is a poor match.
    fraction = delta / np.maximum(255 - plate, 48)
    spread = fraction.max(axis=2) - fraction.min(axis=2)
    neutral = np.clip((.24 - spread) / .13, 0, 1) * np.clip((delta.min(axis=2) + 12) / 12, 0, 1)
    return signal, neutral


def _fold_guide(source, matte, fit):
    size = tuple(max(1, round(n * min(1, 680 / max(source.size)))) for n in source.size)
    pixels = np.asarray(source.resize(size, Image.Resampling.BOX), dtype=np.float32)
    alpha = np.asarray(matte.resize(size, Image.Resampling.BOX))
    plate = _plate_pixels(fit, size, 0, size[1])
    clear = alpha <= 3
    if clear.mean() < .08:
        return None
    error = abs(pixels[:, :, :3] - plate).max(axis=2)
    if np.quantile(error[clear], .90) > 16:
        return None
    signal, neutral = _light_fold(pixels[:, :, :3], plate)
    # Count colors *inside* the mask. Smooth gray cutouts and a sharp edge
    # between a solid white shirt and the plate do not have a fold transition.
    inside = (alpha >= 216) & (neutral > .45)
    faint = inside & (signal >= -2) & (signal <= 27)
    mid = inside & (signal > 27) & (signal <= 58)
    light = inside & (signal > 58)
    radius = max(3, round(min(size) / 36))
    confidence = np.clip(_coverage(faint, radius) / .13, 0, 1)
    confidence *= np.clip(_coverage(mid, radius) / .11, 0, 1)
    confidence *= np.clip(_coverage(light, radius) / .05, 0, 1)
    near_plate = _coverage(clear & (error <= 12), radius * 3)
    confidence *= np.clip(near_plate / .12, 0, 1)
    # Samples that disagree with the fitted backing plate veto nearby edits.
    confidence *= np.clip(1 - _coverage(clear & (error > 16), radius * 3) / .08, 0, 1)
    confidence[confidence < .1] = 0
    seeds = (confidence >= .55) & inside
    if np.count_nonzero(seeds) < max(12, round(radius**2 * .35)):
        return None
    # Metal, white fur and shiny armor can reproduce this range of colors
    # through specular highlights. Look for gradual transitions between the
    # three observed tones rather than a dense field of sharp reflections.
    rgb = pixels[:, :, :3]
    sharp = np.zeros(alpha.shape, dtype=bool)
    sharp[1:] |= np.max(abs(rgb[1:] - rgb[:-1]), axis=2) > 28
    sharp[:, 1:] |= np.max(abs(rgb[:, 1:] - rgb[:, :-1]), axis=2) > 28
    quiet = (_coverage(sharp, radius) < .15) & (_coverage(inside & (signal > 85), radius) < .12)
    if np.mean(quiet[seeds]) < .5:
        return None
    seeds &= quiet
    # Follow a fold around bends and through a quieter part of the same
    # ribbon. The path cannot run across the removed background or through a
    # saturated garment into another low-contrast shape across the frame.
    travel = (alpha > 72) & (signal < 142) & (neutral > .12) & (near_plate > .014)
    path = Image.fromarray(travel.astype(np.uint8)).filter(ImageFilter.MaxFilter(3))
    connected = np.asarray(connected_mask(path, Image.fromarray(seeds.astype(np.uint8)))) > 0
    support = _coverage(connected, max(1, radius / 3))
    thin = _coverage(clear, radius)
    extension = np.clip(near_plate / .19, 0, 1) * np.clip((thin + .18) / .38, 0, 1)
    confidence = np.maximum(confidence * quiet, np.clip(support * 1.6, 0, 1) * extension)
    return Image.fromarray(np.rint(confidence * 255).astype(np.uint8)).resize(source.size, Image.Resampling.BILINEAR)


def refine_auto_material(source_rgba, base_rgba):
    """Conservatively reduce excessive matte coverage and unmix the studio backdrop."""
    if source_rgba.size != base_rgba.size:
        raise ValueError("透明材质分析需要与原图相同尺寸的蒙版")
    width, height = source_rgba.size
    if min(width, height) < 24 or source_rgba.getchannel("A").getextrema() != (255, 255):
        return base_rgba
    matte = base_rgba.getchannel("A")
    if matte.getextrema()[0] > 3:
        return base_rgba
    fit = _sample_backdrop(source_rgba, matte, Image.new("L", source_rgba.size), (0, 0, width, height))
    if fit is None:
        return base_rgba
    guide = _fold_guide(source_rgba, matte, fit)
    if guide is None:
        return base_rgba
    output = base_rgba.copy()
    step = max(1, 131072 // width)
    for first in range(0, height, step):
        end = min(first + step, height)
        box = (0, first, width, end)
        weight = np.asarray(guide.crop(box), dtype=np.float32) / 255
        if not np.any(weight):
            continue
        rgb = np.asarray(source_rgba.crop(box), dtype=np.float32)[:, :, :3]
        base = np.asarray(base_rgba.crop(box))
        plate = _plate_pixels(fit, source_rgba.size, first, end)
        signal, neutral = _light_fold(rgb, plate)
        delta = rgb - plate
        bound = np.maximum(delta / np.maximum(255 - plate, 1), -delta / np.maximum(plate, 1)).max(axis=2)
        target = np.clip(np.maximum(bound, signal / 115), .06, 1)
        weight *= .9 * neutral * np.clip((108 - signal) / 34, 0, 1)
        weight *= np.clip((base[:, :, 3].astype(np.float32) - 127) / 100, 0, 1)
        weight *= target < base[:, :, 3] / 255
        recovered = np.clip(plate + delta / target[:, :, None], 0, 255)
        output.paste(Image.fromarray(_blend_pixels(base, recovered, target, weight)), box)
    return output
