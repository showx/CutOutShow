"""General-purpose subject extraction with the full-frame and detail masks."""

import numpy as np
from PIL import Image, ImageOps, ImageStat


def apply_subject_mask(image, mask):
    if image.size != mask.size:
        raise ValueError("抠图结果与原图尺寸不一致")

    background_mask = mask.point([255] * 17 + [0] * 239)
    stats = ImageStat.Stat(image, background_mask)
    backdrop = np.array(stats.mean[:3] if stats.count[0] >= 64 else [255] * 3)

    pixels = np.array(image)
    rgba = pixels.reshape(-1, 4)
    matte = np.asarray(mask).reshape(-1)
    # Work in strips to bound the extra floating-point storage on large photos.
    strip_size = 128 * 1024
    for start in range(0, len(rgba), strip_size):
        strip = rgba[start:start + strip_size]
        raw = matte[start:start + strip_size]
        alpha = raw.astype(np.float64) * strip[:, 3] / 255
        edge = (raw > 8) & (alpha >= 0.02 * 255) & (alpha < 250)
        scale = alpha[edge, None] / 255
        rgb = strip[edge, :3]
        cleaned = (rgb - (1 - scale) * backdrop) / scale
        # A large correction usually indicates genuine subject color.
        plausible = np.all((cleaned >= -24) & (cleaned <= 279), axis=1)
        rgb[plausible] = np.clip(cleaned[plausible] + 0.5, 0, 255).astype(np.uint8)
        strip[edge, :3] = rgb
        strip[:, 3] = (alpha + 0.5).astype(np.uint8)
        strip[(raw <= 8) | (alpha <= 2)] = 0
    return Image.fromarray(pixels)


def cutout_subject(image, model_path):
    if not model_path:
        raise ValueError("本机尚未配置通用主体模型")
    from cutout import mask_from_image, open_subject_session

    image = ImageOps.exif_transpose(image).convert("RGBA")
    mask = mask_from_image(open_subject_session(model_path), image, str(model_path))
    return apply_subject_mask(image, mask)
