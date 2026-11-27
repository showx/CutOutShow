"""Recover a missing, attached material only when both color and shape support it."""

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from portrait import _apply_matte


def _color_frequency(indices, selection, bins):
    histogram = np.bincount(indices[selection], minlength=bins ** 3).reshape((bins,) * 3)
    histogram = histogram.astype(np.float32)
    for axis in range(3):
        pad = [(0, 0)] * 3
        pad[axis] = (1, 1)
        neighbors = np.pad(histogram, pad, mode="edge")
        histogram = (2 * histogram + np.take(neighbors, np.arange(bins), axis=axis)
                     + np.take(neighbors, np.arange(2, bins + 2), axis=axis)) * .25
    return histogram.ravel()[indices] * (bins ** 3 / max(1, selection.sum()))


def _supported_patches(strong, contacts):
    # Examine contiguous patches at preview resolution. Long, one-pixel color
    # matches in e.g. architecture cannot initiate a recovered solid object.
    seeds = np.asarray(Image.fromarray(strong.astype(np.uint8)).filter(ImageFilter.MinFilter(7)))
    labels = Image.fromarray(strong.astype(np.int32))
    next_label = 2
    for y, x in zip(*np.nonzero(seeds)):
        point = int(x), int(y)
        if labels.getpixel(point) == 1:
            ImageDraw.floodfill(labels, point, next_label)
            next_label += 1
    if next_label == 2:
        return None
    labels = np.asarray(labels)
    area = np.bincount(labels.ravel(), minlength=next_label)
    overlap = np.bincount(labels.ravel(), contacts.ravel(), minlength=next_label)
    interior = np.bincount(labels.ravel(), seeds.ravel(), minlength=next_label)
    accepted = ((area > .001 * labels.size) & (area < .075 * labels.size) &
                (overlap > 1.2 * np.sqrt(area)) & (interior > .18 * area))
    accepted[:2] = False
    accepted[np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1]))] = False
    return accepted[labels] if np.any(accepted) else None


def _path_cost(seeds, cost_x, cost_y):
    # Restricted to a narrow band around confirmed material. Crossing a
    # visible ink outline costs more than following the same color stroke.
    distance = np.where(seeds, 0, 1e5).astype(np.float32)
    for _ in range(22):
        distance[:, 1:] = np.minimum(distance[:, 1:], distance[:, :-1] + cost_x)
        distance[:, :-1] = np.minimum(distance[:, :-1], distance[:, 1:] + cost_x)
        distance[1:] = np.minimum(distance[1:], distance[:-1] + cost_y)
        distance[:-1] = np.minimum(distance[:-1], distance[1:] + cost_y)
    return distance


def _proposal(rgb, alpha):
    solid = alpha > 235
    if solid.mean() < .04 or solid.mean() > .79:
        return None
    mask = Image.fromarray(solid.astype(np.uint8) * 255)
    coarse = mask.resize(tuple(max(1, n // 8) for n in mask.size), Image.Resampling.BOX)
    neighborhood = coarse.filter(ImageFilter.MaxFilter(13)).resize(mask.size, Image.Resampling.BILINEAR)
    distant = (alpha < 3) & (np.asarray(neighborhood) < 3)
    if distant.mean() < .045:
        return None
    bins = 20
    quantized = rgb.astype(np.int32) * bins // 256
    indices = np.ravel_multi_index(quantized.transpose(2, 0, 1), (bins,) * 3)
    foreground = _color_frequency(indices, alpha > 240, bins)
    background = _color_frequency(indices, distant, bins)
    odds = foreground / (.14 + background)
    contacts = Image.fromarray(((alpha > 205) & (odds > 4)).astype(np.uint8))
    contacts = np.asarray(contacts.filter(ImageFilter.MaxFilter(13)))
    strong = (alpha < 205) & (foreground > 1) & (odds > 7)
    if np.count_nonzero(strong) < .001 * alpha.size:
        return None
    patches = _supported_patches(strong, contacts)
    if patches is None or patches.sum() > .15 * solid.sum():
        return None
    allowed = np.asarray(Image.fromarray(patches.astype(np.uint8)).filter(ImageFilter.MaxFilter(25))) != 0
    photo = rgb.astype(np.int16)
    cost_x = 1 + .9 * np.minimum(np.max(abs(photo[:, 1:] - photo[:, :-1]), axis=2), 80)
    cost_y = 1 + .9 * np.minimum(np.max(abs(photo[1:] - photo[:-1]), axis=2), 80)
    near_fg = _path_cost(patches, cost_x, cost_y)
    near_bg = _path_cost((~allowed) | (odds < .9), cost_x, cost_y)
    confidence = near_bg - near_fg + np.clip(9 * np.log2(odds + .01), -22, 22) - 12
    return Image.fromarray(np.rint(255 * allowed * np.clip((confidence + 5) / 10, 0, 1)).astype(np.uint8))


def recover_attached(source_rgba, base_rgba):
    """Reattach solid material recurring in the subject and rare in the backing plate."""
    if source_rgba.size != base_rgba.size:
        raise ValueError("原图和初始蒙版尺寸不同")
    if source_rgba.getchannel("A").getextrema()[0] < 255:
        return base_rgba
    scale = min(1, 640 / max(source_rgba.size))
    size = tuple(max(1, round(n * scale)) for n in source_rgba.size)
    small = source_rgba.resize(size, Image.Resampling.BOX)
    alpha = base_rgba.getchannel("A")
    proposal = _proposal(np.asarray(small)[:, :, :3], np.asarray(alpha.resize(size, Image.Resampling.BOX)))
    if proposal is None:
        return base_rgba
    guide = proposal.resize(source_rgba.size, Image.Resampling.BILINEAR)
    box = guide.getbbox()
    if not box:
        return base_rgba
    border = max(12, round(6 / scale))
    box = (max(0, box[0] - border), max(0, box[1] - border),
           min(source_rgba.width, box[2] + border), min(source_rgba.height, box[3] + border))
    source = source_rgba.crop(box)
    guide = guide.crop(box)
    # The proposal is additional evidence, not a replacement matte. Source
    # resolution color alignment is confined to this patch. Existing opacity
    # is never reduced and unrelated RGB is preserved byte-for-byte.
    refined = _apply_matte(source, source.convert("RGB"), guide)
    new = ImageChops.darker(refined.getchannel("A"), guide.filter(ImageFilter.MaxFilter(3)))
    refined.putalpha(new)
    gained = ImageChops.subtract(new, alpha.crop(box)).point([0] + [255] * 255)
    if not gained.getbbox():
        return base_rgba
    result = base_rgba.copy()
    result.paste(refined, box[:2], gained)
    return result
