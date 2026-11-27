"""Brush-limited, color-aware selections sampled from the original image."""

import numpy as np
from PIL import Image, ImageChops, ImageDraw

from wand import connected_mask, similar_colors


def _quick_candidates(photo, centerline, tolerance):
    """Compare to the closest visible centerline sample using city-block distance."""
    pixels = np.asarray(photo)
    height, width = pixels.shape[:2]
    line = np.asarray(centerline)
    seeds = [np.flatnonzero((line[y] != 0) & (pixels[y, :, 3] != 0)).astype(np.int16)
             for y in range(height)]
    eligible = np.zeros((height, width), dtype=np.uint8)
    if not any(s.size for s in seeds):
        return Image.fromarray(eligible)

    # A separable distance transform finds a local reference without growing
    # across a gradient. Stripes bound temporary memory on original-size art.
    stripe_width = max(1, 262144 // height)
    limit = round(255 * tolerance)
    maximum_distance = width + height + 1
    flat = pixels.reshape(-1, 4)
    for left in range(0, width, stripe_width):
        right = min(width, left + stripe_width)
        x = np.arange(left, right, dtype=np.int32)
        distance = np.full((height, len(x)), maximum_distance, dtype=np.int16)
        origin = np.zeros(distance.shape, dtype=np.int32)
        for y, row in enumerate(seeds):
            if row.size:
                insertion = np.searchsorted(row, x)
                before = row[np.maximum(insertion - 1, 0)]
                after = row[np.minimum(insertion, row.size - 1)]
                nearest = np.where(abs(x - before) <= abs(x - after), before, after)
                distance[y] = abs(x - nearest)
                origin[y] = y * width + nearest.astype(np.int32)
            if y:
                above = distance[y - 1] + 1
                closer = above < distance[y]
                np.copyto(origin[y], origin[y - 1], where=closer)
                np.minimum(above, distance[y], out=distance[y])
        for y in range(height - 2, -1, -1):
            below = distance[y + 1] + 1
            closer = below < distance[y]
            np.copyto(origin[y], origin[y + 1], where=closer)
            np.minimum(below, distance[y], out=distance[y])
        local = pixels[:, left:right]
        nearest_rgb = flat[origin, :3].astype(np.int16)
        error = np.max(abs(local[:, :, :3] - nearest_rgb), axis=2)
        eligible[:, left:right] = (local[:, :, 3] > 0) & (error <= limit)
    return Image.fromarray(eligible)


def color_brush_mask(source, box, brush, points, stroke):
    """Keep connected matching pixels in the brush; preserve its soft falloff."""
    photo = source.crop(box)
    local_points = [(x - box[0], y - box[1]) for x, y in points]
    centerline = Image.new("L", photo.size)
    draw = ImageDraw.Draw(centerline)
    if len(local_points) == 1:
        draw.point(local_points[0], fill=1)
    else:
        draw.line(local_points, fill=1, width=1)
    tolerance = stroke.get("tolerance", 0.08)
    if stroke["tool"] == "background-erase" or len(local_points) == 1:
        sample = photo.getpixel(local_points[0])
        if not sample[3]:
            return Image.new("L", photo.size)
        candidates = similar_colors(photo, sample, tolerance)
    else:
        candidates = _quick_candidates(photo, centerline, tolerance)
    eligible = ImageChops.darker(candidates, brush)
    selected = connected_mask(eligible, centerline)
    return ImageChops.darker(brush, selected)
