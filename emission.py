"""Extract an ordinary straight-alpha PNG from light on a uniform plate."""

import numpy as np

from glow import _background, _matte_on_background, _small_copy


def extract_emission(image_rgba):
    image = image_rgba.convert("RGBA")
    # Straight-alpha artwork already carries the artist's coverage and colors.
    if image.getextrema()[3][0] < 255:
        return image
    preview = _small_copy(image)
    backdrop = _background(preview)
    if backdrop is not None:
        color, noise = backdrop
        rgb = np.asarray(preview)[:, :, :3]
        rim = np.concatenate((rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]))
        deviations = np.max(np.abs(rim - color), axis=1)
        if np.mean(deviations <= max(12, 3 * noise)) >= 0.65:
            return _matte_on_background(image, backdrop, exact_range=True)
    raise ValueError("纯光效需要黑色或近似纯色背景，请使用人物或手动抠图")
