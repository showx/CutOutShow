"""Local color matting for artwork on a predominantly uniform background."""

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


def _small_copy(image):
    size = image.size
    scale = min(1.0, 768.0 / max(size))
    return image.resize(tuple(max(1, round(n * scale)) for n in size),
                        Image.Resampling.BOX).convert("RGBA")


def _background(preview):
    pixels = np.asarray(preview)
    rim = np.concatenate((pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]))
    visible = rim[rim[:, 3] >= 248, :3]
    # An already isolated PNG can have arbitrary RGB in transparent pixels.
    if np.count_nonzero(rim[:, 3] == 0) >= len(rim) / 4 or not len(visible):
        return None
    samples = visible.astype(np.int32)
    bins = samples // 16
    keys = bins[:, 0] * 256 + bins[:, 1] * 16 + bins[:, 2]
    seed = np.median(samples[keys == np.bincount(keys).argmax()], axis=0)
    nearby = np.max(np.abs(samples - seed), axis=1) <= 20
    color = np.median(samples[nearby], axis=0).astype(np.float32)
    deviations = np.max(np.abs(samples[nearby] - color), axis=1)
    noise = min(8.0, float(np.percentile(deviations, 85)))
    return color, noise


def _solid_regions(inside, signal, noise):
    # Label horizontal runs in a bounded-size preview. Selecting whole color
    # regions follows the drawing's contours, even when its dark grooves are
    # much narrower than the body. Growing square seeds leaves visible boxes.
    labels = np.zeros(inside.shape, dtype=np.int32)
    parents = [0]

    def root(label):
        while parents[label] != label:
            parents[label] = parents[parents[label]]
            label = parents[label]
        return label

    previous = []
    for y, row in enumerate(inside):
        bounds = np.flatnonzero(np.diff(row, prepend=False, append=False))
        runs = []
        index = 0
        for left, right in zip(bounds[::2], bounds[1::2]):
            while index < len(previous) and previous[index][1] <= left:
                index += 1
            overlap = index
            label = 0
            while overlap < len(previous) and previous[overlap][0] < right:
                owner = root(previous[overlap][2])
                if label:
                    parents[owner] = label
                else:
                    label = owner
                overlap += 1
            if not label:
                label = len(parents)
                parents.append(label)
            runs.append((left, right, label))
            labels[y, left:right] = label
        previous = runs
    labels = np.array([root(i) for i in range(len(parents))])[labels]
    area = np.bincount(labels.ravel())
    visible = np.bincount(labels.ravel(), (signal > max(1, 2 * noise)).ravel())
    accepted = (area >= 28) & (visible >= area * 0.65)
    accepted[0] = False
    return accepted[labels]


def _opacity_guide(subject_mask, preview, color, noise):
    # Trace abrupt color transitions, not just bright pixels. A solid dark
    # hull can sit inside a bright outline while a glowing trail fades
    # smoothly toward the background.
    rgb = np.asarray(preview.convert("RGB"), dtype=np.float32)
    gradient = np.zeros(rgb.shape[:2], dtype=np.float32)
    horizontal = np.max(np.abs(rgb[:, 1:] - rgb[:, :-1]), axis=2)
    vertical = np.max(np.abs(rgb[1:] - rgb[:-1]), axis=2)
    np.maximum(gradient[:, 1:], horizontal, out=gradient[:, 1:])
    np.maximum(gradient[:, :-1], horizontal, out=gradient[:, :-1])
    np.maximum(gradient[1:], vertical, out=gradient[1:])
    np.maximum(gradient[:-1], vertical, out=gradient[:-1])
    barrier = gradient > 35
    flooded = Image.new("L", (preview.width + 2, preview.height + 2))
    flooded.paste(Image.fromarray(barrier.astype(np.uint8) * 255), (1, 1))
    ImageDraw.floodfill(flooded, (0, 0), 128)
    inside = np.asarray(flooded)[1:-1, 1:-1] == 0
    # Require sustained color behind the contour. This leaves small sparks
    # and the inside of large, background-colored openings in the soft matte.
    signal = np.max(np.abs(rgb - color), axis=2)
    solid = _solid_regions(inside, signal, noise)
    base = Image.fromarray(solid.astype(np.uint8) * 255)
    coverage = np.asarray(base.filter(ImageFilter.GaussianBlur(2.0)))
    # A fully enclosed dark detail is opaque where surrounding solid
    # material covers most of the neighborhood. Otherwise retain the soft
    # color estimate (including holes that actually reveal the backdrop).
    tiny_detail = inside & (coverage > 58)
    nearby = np.asarray(base.filter(ImageFilter.MaxFilter(3))) != 0
    adjacent_material = barrier & nearby & ((signal > 20) | (coverage > 85))
    body = Image.fromarray(((solid | tiny_detail | adjacent_material) * 255).astype(np.uint8))
    protected = np.array(body.filter(ImageFilter.GaussianBlur(0.65)))
    # Keep genuine interior samples and seams opaque, but avoid turning a
    # background pixel just outside a bright edge into a dark colored rim.
    protected[solid | tiny_detail | (barrier & (coverage > 130))] = 255
    protected[(~inside) & (signal <= max(1, 2 * noise)) & (coverage < 80)] = 0
    if subject_mask is not None:
        if not isinstance(subject_mask, Image.Image):
            values = np.asarray(subject_mask)
            if np.issubdtype(values.dtype, np.floating):
                values = np.clip(values * 255.0, 0, 255)
            subject_mask = Image.fromarray(values.astype(np.uint8))
        guide = subject_mask.resize(preview.size, Image.Resampling.BILINEAR)
        confidence = np.asarray(guide.convert("L").filter(ImageFilter.GaussianBlur(0.75)),
                                dtype=np.float32) / 255.0
        # A detailed surface supplies independent evidence for keeping the
        # model's matte, while a smooth plume should mostly retain its color
        # matte, even if a general-purpose model recognizes the whole flame.
        contrast = np.clip((gradient - 3) / 35, 0, 1)
        textured = Image.fromarray(np.rint(255 * contrast).astype(np.uint8))
        textured = np.asarray(textured.filter(ImageFilter.GaussianBlur(2.0))) / np.float32(255)
        material = 0.12 + 0.88 * (1.0 - (1.0 - textured) ** 2)
        # High-confidence near-background pixels can be intentional black ink.
        similar = np.clip((30.0 - signal) / 22.0, 0, 1)
        material = np.maximum(material, similar * confidence ** 12)
        support = material * confidence ** 1.4
        protected = np.maximum(protected, np.rint(255 * support).astype(np.uint8))
    return Image.fromarray(protected)


def _canvas_mask(mask, size):
    if mask is None:
        return None
    mask = mask.convert("L")
    if mask.size != size:
        mask = mask.resize(size, Image.Resampling.BILINEAR)
    return mask


def cutout_glow(image, subject_mask=None, keep=None, remove=None):
    """Return straight-alpha RGBA. Help masks are grayscale, removal wins.

    subject_mask may also be a 2-D float array with values in [0, 1].
    Existing input transparency bounds the opacity of the result.
    """
    preview = _small_copy(image)
    backdrop = _background(preview)
    protect = None
    if backdrop is not None:
        color, noise = backdrop
        protect = _opacity_guide(subject_mask, preview, color, noise)
        protect = _canvas_mask(protect, image.size)
    return _matte_on_background(image, backdrop, protect, keep, remove)


def _matte_on_background(image, backdrop, protect=None, keep=None, remove=None, *, exact_range=False):
    if backdrop is not None:
        color, noise = backdrop
    keep = _canvas_mask(keep, image.size)
    remove = _canvas_mask(remove, image.size)
    result = Image.new("RGBA", image.size)
    # The foreground and compositing calculations need several float planes.
    # Work in strips so their memory use does not grow with image height.
    strip = max(1, min(image.height, 262144 // image.width))
    for top in range(0, image.height, strip):
        box = (0, top, image.width, min(image.height, top + strip))
        pixels = np.array(image.crop(box).convert("RGBA"))
        if backdrop is None:
            opacity = np.ones(pixels.shape[:2], dtype=np.float32)
        else:
            rgb = pixels[:, :, :3].astype(np.float32)
            delta = rgb - color
            distance = np.max(np.abs(delta), axis=2)
            # Minimum opacity needed for this color on the estimated ground.
            # Denominator floors prevent near-black/near-white channel noise
            # from creating opaque flecks.
            upper_range = 255.0 - color
            if exact_range and noise == 0:
                light_divisor = np.maximum(upper_range, 1)
                dark_divisor = np.maximum(color, 1)
            else:
                light_divisor = np.where(upper_range < 32, 255.0, upper_range)
                dark_divisor = np.where(color < 32, 255.0, color)
            lighter = delta / light_divisor
            darker = -delta / dark_divisor
            opacity = np.maximum(lighter, darker).max(axis=2)
            if noise > 0:
                opacity *= np.clip((distance - noise) / max(1.0, 2 * noise), 0, 1)
            if protect is not None:
                opacity = np.maximum(opacity, np.asarray(protect.crop(box)) / np.float32(255))
        if keep is not None:
            opacity = np.maximum(opacity, np.asarray(keep.crop(box)) / np.float32(255))
        if backdrop is not None:
            # Recover the foreground color before changing backgrounds. Simply
            # applying an alpha mask leaves the original ground in the glow.
            straight = color + delta / np.maximum(opacity[:, :, None], 1.0 / 255)
            pixels[:, :, :3] = np.rint(np.clip(straight, 0, 255)).astype(np.uint8)
        if remove is not None:
            opacity *= 1.0 - np.asarray(remove.crop(box)) / np.float32(255)
        pixels[:, :, 3] = np.rint(pixels[:, :, 3] * opacity).astype(np.uint8)
        pixels[pixels[:, :, 3] == 0] = 0
        result.paste(Image.fromarray(pixels), (0, top))
    return result
