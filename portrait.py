"""CPU portrait matting. Existing transparent pixels may contain arbitrary RGB."""

import numpy as np
from PIL import Image, ImageChops, ImageFilter


def _fit_size(size, limit):
    scale = min(1.0, limit / max(size))
    return tuple(max(1, round(n * scale)) for n in size)


def _model_input(image):
    alpha = image.getchannel("A")
    if alpha.getextrema()[0] == 255:
        return image.convert("RGB")
    # Partially keyed photos often carry the old white or gray backdrop in
    # low-opacity pixels. Invisible RGB is never evidence of a backdrop color.
    sample = image.resize(_fit_size(image.size, 384), Image.Resampling.NEAREST)
    pixels = np.asarray(sample)
    faint = pixels[(pixels[:, :, 3] > 0) & (pixels[:, :, 3] < 96), :3]
    backdrop = (180, 180, 180)
    if len(faint) >= max(8, pixels.shape[0] * pixels.shape[1] // 100):
        median = np.median(faint, axis=0)
        close = np.max(np.abs(faint - median), axis=1) <= 18
        if np.mean(close) >= 0.6 and np.ptp(median) <= 32:
            backdrop = tuple(int(v) for v in median)
    composite = Image.new("RGB", image.size, backdrop)
    composite.paste(image, mask=alpha)
    return composite


def _damaged_alpha(source_alpha, matte):
    # Intentional translucent areas on an already isolated PNG stay intact.
    # Repair requires BOTH a faded body and leftover background beyond it.
    size = _fit_size(matte.size, 512)
    old = np.asarray(source_alpha.resize(size, Image.Resampling.NEAREST))
    subject = np.asarray(matte.resize(size, Image.Resampling.BILINEAR))
    inside, outside = old[subject >= 224], old[subject <= 12]
    if not len(inside) or not len(outside):
        return False
    faded_body = np.mean((inside > 0) & (inside <= 228)) >= 0.12
    residual_bg = np.mean((outside > 0) & (outside < 245)) >= 0.05
    return faded_body and residual_bg


def _edge_references(composite, matte):
    """Estimate both sides of the contour from nearby trusted pixels."""
    size = _fit_size(composite.size, 1280)
    rgb = composite.resize(size, Image.Resampling.BILINEAR)
    mask = matte.resize(size, Image.Resampling.BILINEAR)
    # Leave some space between the calibration samples and the model edge.
    # A misplaced edge often includes several pixels of the previous backdrop.
    inset = ImageFilter.MinFilter(5 if min(size) >= 96 else 3)
    radius = max(5, min(size) / 90)
    def sample(labels):
        values = rgb.copy()
        values.putalpha(labels.filter(inset))
        return values.convert("RGBa").filter(ImageFilter.GaussianBlur(radius)).convert("RGBA")
    fg = sample(mask.point(lambda a: 255 if a >= 247 else 0))
    bg = sample(mask.point(lambda a: 255 if a <= 5 else 0))
    # Thin strands may have no fully opaque seed. Normalize their measured
    # contrast to the model's local average coverage, using a neighborhood
    # wide enough to include the model's displaced or blurred contour.
    diff = np.abs(np.asarray(rgb, dtype=np.int16) - np.asarray(bg.convert("RGB"), dtype=np.int16))
    signal = Image.fromarray(np.max(diff, axis=2).astype(np.uint8))
    blur = ImageFilter.GaussianBlur(radius)
    geometry = Image.merge("RGB", (mask.filter(inset), mask.filter(blur), signal.filter(blur)))
    # Grayscale opening removes narrow bright ridges from the contrast map.
    # Only their excess can justify recovering strands beyond the model.
    smooth = signal.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    ridge = ImageChops.subtract(signal, smooth).filter(ImageFilter.GaussianBlur(0.55))
    return fg, bg, geometry, ridge


def _reference_strip(ref, width, height, top, bottom):
    box = (0, top * ref.height / height, ref.width, bottom * ref.height / height)
    return np.asarray(ref.resize((width, bottom - top), Image.Resampling.BILINEAR, box=box),
                      dtype=np.float32)


def _align_edge(photo, alpha, fg, bg, geometry, ridge):
    # Only where trusted samples exist on both sides, solve the compositing
    # equation along their color line. This uses the original image grid,
    # including strand detail that is narrower than a pixel of the model.
    axis = fg[:, :, :3] - bg[:, :, :3]
    observed = photo - bg[:, :, :3]
    norm = np.sum(axis * axis, axis=2)
    projection = np.clip(np.sum(observed * axis, axis=2) / np.maximum(norm, 1), 0, 1)
    residual = np.max(np.abs(observed - projection[:, :, None] * axis), axis=2)
    contrast = np.max(np.abs(axis), axis=2)
    support = np.clip(np.minimum(fg[:, :, 3], bg[:, :, 3]) / 20, 0, 1)
    separation = np.clip((contrast - 9) / 36, 0, 1)
    fit = 1 / (1 + (residual / (3 + 0.14 * contrast)) ** 2)
    weight = support * separation * fit
    local_coverage = geometry[:, :, 1] / 255
    local_signal = geometry[:, :, 2]
    distance = np.max(np.abs(observed), axis=2)
    strand = np.clip(local_coverage * distance / np.maximum(local_signal, 1), 0, 1)
    strand_support = (np.clip(bg[:, :, 3] / 48, 0, 1)
                      * np.clip(local_coverage * 16, 0, 1)
                      * np.clip((local_signal - 2) / 8, 0, 1))
    estimate = alpha + strand_support * (strand - alpha)
    estimate += weight * (projection - estimate)
    # Inside the contour, pale skin, hair highlights and white clothing can
    # look identical to the backdrop. Keep an unconditional geometric core.
    inset = geometry[:, :, 0] / 255
    floor = np.maximum(inset, alpha ** 6)
    estimate = np.maximum(estimate, floor)
    # A cast shadow may align with the character's color line. Do not allow
    # an unpredicted pixel to become solid on the strength of RGB alone.
    strand_strength = np.clip((ridge - 3) / 25, 0, 1)
    expansion = np.minimum(0.55, 3 * local_coverage) * np.minimum(1, 4 * alpha + strand_strength)
    estimate = np.minimum(estimate, alpha + expansion)
    return np.where(estimate >= 0.993, 1, estimate)


def _apply_matte(image, composite, prediction, keep=None, remove=None):
    if not isinstance(prediction, Image.Image):
        prediction = Image.fromarray(np.rint(np.clip(prediction, 0, 1) * 255).astype(np.uint8))
    matte = prediction.convert("L")
    if matte.size != image.size:
        raise ValueError("抠图结果与原图尺寸不一致")
    # Remove numerical dust in clear background and saturate confident solids.
    matte = matte.point(lambda v: round(min(1, max(0, (v - 2) / 249)) * 255))
    old = image.getchannel("A")
    opaque = old.getextrema()[0] == 255
    repair = not opaque and _damaged_alpha(old, matte)
    fore_ref, back_ref, shape_ref, ridge_ref = _edge_references(composite, matte)
    width, height = image.size
    output = Image.new("RGBA", image.size)
    strip_height = max(1, 262144 // width)
    for top in range(0, height, strip_height):
        bottom = min(height, top + strip_height)
        box = (0, top, width, bottom)
        pixels = np.array(image.crop(box))
        alpha = np.array(matte.crop(box), dtype=np.float32) / 255
        original = pixels[:, :, 3].astype(np.float32) / 255
        bg = _reference_strip(back_ref, width, height, top, bottom)
        if opaque or repair:
            fg = _reference_strip(fore_ref, width, height, top, bottom)
            photo = np.asarray(composite.crop(box), dtype=np.float32)
            shape = _reference_strip(shape_ref, width, height, top, bottom)
            ridge = _reference_strip(ridge_ref, width, height, top, bottom)
            prior = alpha
            alpha = _align_edge(photo, prior, fg, bg, shape, ridge)
        if repair:
            # The model determines opacity in the damaged body. At delicate
            # boundaries, retain the lower opacity from the original cutout.
            core = np.clip((prior - 0.35) / 0.55, 0, 1)
            alpha = np.maximum(alpha, original * prior ** 4)
            alpha = np.minimum(alpha, original + core * (1 - original))
        elif not opaque:
            alpha = np.minimum(alpha, original)
        if keep is not None:
            alpha = np.maximum(alpha, np.array(keep.crop(box), dtype=np.float32) / 255)
            if not repair:
                alpha = np.minimum(alpha, original)
        alpha[original == 0] = 0
        # Estimate foreground RGB at the matting edge before applying manual
        # removal. An erase brush changes coverage, not the foreground color.
        source_rgb = (np.asarray(composite.crop(box), dtype=np.float32) if repair
                      else pixels[:, :, :3].astype(np.float32))
        confidence = np.clip(bg[:, :, 3].astype(np.float32) / 32, 0, 1)
        if not opaque and not repair:
            # Existing soft edges already have their own straight RGB.
            confidence *= np.clip((original - 0.90) / 0.10, 0, 1)
        correction = (source_rgb - bg[:, :, :3]) * ((1 - alpha) / np.maximum(alpha, 0.06))[:, :, None]
        pixels[:, :, :3] = np.rint(np.clip(source_rgb + correction * confidence[:, :, None], 0, 255))
        if remove is not None:
            alpha *= 1 - np.array(remove.crop(box), dtype=np.float32) / 255
        pixels[:, :, 3] = np.rint(alpha * 255)
        pixels[pixels[:, :, 3] == 0] = 0
        output.paste(Image.fromarray(pixels), (0, top))
    return output


def cutout_portrait(image, model_path, keep=None, remove=None, regions=None):
    """Extract an original-size RGBA portrait using a local ONNX model."""
    if not model_path:
        raise ValueError("人物抠图需要配置本地模型")
    from cutout import subject_guidance
    from material import refine_material_regions, validate_material_regions

    validate_material_regions(regions)
    image = image.convert("RGBA")
    composite = _model_input(image)
    base = _apply_matte(image, composite, subject_guidance(composite, model_path), keep, remove)
    if not regions:
        return base
    if any(r.get("kind") in ("keep", "remove") for r in regions):
        from mask_tools import apply_mask_tools

        result = apply_mask_tools(image, base, regions, [])
    else:
        result = refine_material_regions(image, base, regions)
    # Explicit keep/erase brush marks win over an overlapping material selection.
    for brush in (keep, remove):
        if brush is not None:
            result.paste(base, mask=brush)
    return result
