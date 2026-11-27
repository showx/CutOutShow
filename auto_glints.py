"""Recover compact light sources attached to a foreground edge in a flattened image."""

import numpy as np
from PIL import Image, ImageFilter


def _brightness(rgb):
    # A nearly white core is much stronger evidence of an emitter than a
    # single clipped channel on a brightly colored garment or surface.
    return .55 * rgb.min(axis=2) + .45 * rgb.mean(axis=2)


def _glint_profile(rgb, luminance, alpha, center, distance, rings, sectors):
    solid = alpha > 165
    if not np.any(solid):
        return None
    profile = []
    for ring in rings:
        usable = ring & (alpha < 100)
        if np.count_nonzero(usable) < 4:
            return None
        profile.append(np.median(luminance[usable]))
    profile = np.array(profile)
    contrast = center - profile[-1]
    if contrast < 45 or np.any(np.diff(profile) > 5):
        return None
    levels = (profile - profile[-1]) / contrast
    radii = (2.5, 4, 6, 9, 13, 18)
    r = radii[max(0, np.count_nonzero(levels > .55) - 1)]
    if r > 9 or np.min(distance[solid]) > min(20, r * 4):
        return None
    # Reject binary dots with a hard border and broad plateaus. The halo
    # must visibly pass through both the shoulder and the tail of its falloff.
    if not np.any((levels > .12) & (levels < .66)) or not np.any((levels > .62) & (levels < .98)):
        return None
    outer = (distance >= r * 1.8) & (distance <= r * 3) & (alpha < 90)
    colors = []
    for sector in sectors:
        samples = rgb[outer & sector]
        if len(samples) >= 5:
            colors.append(np.median(samples, axis=0))
    if len(colors) < 8:
        return None
    colors = np.array(colors)
    # A wave, collar or cloud edge tends to be bright in just one direction.
    # Reject it if the backing colors disagree around the candidate light.
    dispersion = np.quantile(colors, .85, axis=0) - np.quantile(colors, .15, axis=0)
    if dispersion.max() > .38 * contrast or np.std(_brightness(colors[None, :, :])) > contrast * .15:
        return None
    return r, np.median(colors, axis=0)


def _restore_patch(source, output, x, y, radius, plate, peak):
    margin = 3 * radius
    box = (max(0, int(x - margin)), max(0, int(y - margin)),
           min(source.width, int(x + margin + 1)), min(source.height, int(y + margin + 1)))
    rgb = np.asarray(source.crop(box), dtype=np.float32)[:, :, :3]
    pixels = np.array(output.crop(box))
    yy, xx = np.mgrid[box[1]:box[3], box[0]:box[2]]
    radial = np.hypot(yy - y, xx - x) / radius
    background = .55 * np.min(plate) + .45 * np.mean(plate)
    signal = np.clip((_brightness(rgb) - background) / max(1, peak - background), 0, 1)
    # A warm or cool halo can clip one channel before its center reaches
    # white. Respect that channel's required coverage when recovering RGB.
    channel_bound = np.maximum((rgb - plate) / np.maximum(255 - plate, 48), 0).max(axis=2)
    signal = np.minimum(np.maximum(signal, channel_bound), 1.8 * signal)
    envelope = 1.6 * np.exp(-(radial / 1.6) ** 2) * np.clip((3 - radial) / .8, 0, 1)
    light = np.minimum(signal, envelope)
    color = np.clip(plate + (rgb - plate) / np.maximum(light[:, :, None], .01), 0, 255)
    # Place the recovered light behind the existing subject. Solid fingers
    # and soft foreground edges keep their own color and opacity.
    original = pixels[:, :, 3] / np.float32(255)
    added = light * (1 - original)
    final = original + added
    active = added >= 1 / 510
    combined = pixels[:, :, :3] * original[:, :, None] + color * added[:, :, None]
    pixels[active, :3] = np.rint(combined[active] / final[active, None]).clip(0, 255)
    pixels[active, 3] = np.rint(255 * final[active])
    output.paste(Image.fromarray(pixels), box)


def recover_local_glints(source_rgba, base_rgba):
    """Add only localized soft light cores with a nearby, established foreground matte."""
    if source_rgba.size != base_rgba.size:
        raise ValueError("发光分析需要与原图相同尺寸的蒙版")
    if source_rgba.getchannel("A").getextrema() != (255, 255):
        return base_rgba
    scale = min(1, 1024 / max(source_rgba.size))
    size = tuple(max(1, round(n * scale)) for n in source_rgba.size)
    if min(size) < 49:
        return base_rgba
    rgb = np.asarray(source_rgba.convert("RGB").resize(size, Image.Resampling.BOX), dtype=np.float32)
    alpha = np.asarray(base_rgba.getchannel("A").resize(size, Image.Resampling.BOX))
    luminance = _brightness(rgb)
    gray = Image.fromarray(np.uint8(np.rint(luminance)))
    core = np.asarray(gray.filter(ImageFilter.GaussianBlur(1)), dtype=np.float32)
    ambient = np.asarray(gray.filter(ImageFilter.GaussianBlur(7.5)), dtype=np.float32)
    maxima = np.asarray(Image.fromarray(np.uint8(core)).filter(ImageFilter.MaxFilter(9)))
    nearby = Image.fromarray(np.uint8(alpha > 165) * 255).filter(ImageFilter.BoxBlur(20))
    possible = (core >= maxima) & (core >= 218) & (core - ambient > 18) & (alpha < 60) & (np.asarray(nearby) > 0)
    idx = np.flatnonzero(possible)
    ranked = idx[np.argsort(-(core - ambient).ravel()[idx])[:256]]
    yy, xx = np.mgrid[-24:25, -24:25]
    distance = np.hypot(yy, xx)
    angle = np.arctan2(yy, xx)
    rings = [(distance >= r * .8) & (distance <= r * 1.2) for r in (2.5, 4, 6, 9, 13, 18)]
    sectors = [(angle >= i * np.pi / 6) & (angle < (i + 1) * np.pi / 6) for i in range(-6, 6)]
    output = base_rgba
    visited = np.zeros(alpha.shape, dtype=bool)
    for index in ranked:
        y, x = divmod(index, size[0])
        if not (24 <= x < size[0] - 24 and 24 <= y < size[1] - 24) or visited[y, x]:
            continue
        box = np.s_[y-24:y+25, x-24:x+25]
        profile = _glint_profile(rgb[box], luminance[box], alpha[box], core[y, x], distance, rings, sectors)
        if profile is not None:
            r, plate = profile
            visited[box] |= distance < max(8, r * 2)
            if output is base_rgba:
                output = base_rgba.copy()
            _restore_patch(source_rgba, output, (x + .5) * source_rgba.width / size[0] - .5,
                           (y + .5) * source_rgba.height / size[1] - .5, r / scale, plate, core[y, x])
    return output
