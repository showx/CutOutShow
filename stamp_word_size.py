"""Size a stamped DOCX by optimizing its raster media while preserving editable parts."""

from copy import copy
from io import BytesIO
from math import ceil
import re
from shutil import copyfileobj
from typing import NamedTuple
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from image_limits import MAX_SOURCE_PIXELS
from stamp_quality import validate_quality


class _Profile(NamedTuple):
    picture_edge: int
    seal_edge: int
    jpeg_quality: int
    colors: int


# DOCX drawings carry physical extents. These bounds change the bitmap detail,
# leaving each drawing's dimensions, page anchor and rotation in the XML intact.
_PROFILES = (
    _Profile(2400, 600, 88, 0),
    _Profile(1800, 480, 84, 256),
    _Profile(1440, 360, 77, 192),
    _Profile(1200, 280, 72, 128),
    _Profile(1024, 180, 65, 64),
)
_RASTER = re.compile(r"word/media/[^/]+\.(?:png|jpe?g)", re.I)
_SEAL = re.compile(r"word/media/company-seal-\d+\.png", re.I)


def _indexed_png(image, colors):
    if image.mode == "RGB":
        return image.quantize(colors=colors, method=Image.Quantize.FASTOCTREE)
    # Keep every fully transparent pixel transparent after palette reduction.
    indexed = image.quantize(colors=colors - 1, method=Image.Quantize.FASTOCTREE)
    clear = colors - 1
    palette = bytearray(indexed.getpalette("RGBA")).ljust(colors * 4, b"\0")
    palette[clear * 4:clear * 4 + 4] = b"\0\0\0\0"
    indexed.putpalette(bytes(palette), rawmode="RGBA")
    indexed.paste(clear, mask=image.getchannel("A").point(lambda a: 255 if a == 0 else 0))
    return indexed


def _compress_image(data, name, profile, remaining_pixels):
    fmt = "PNG" if name.lower().endswith(".png") else "JPEG"
    try:
        with Image.open(BytesIO(data), formats=[fmt]) as source:
            pixels = source.width * source.height
            if (pixels > min(MAX_SOURCE_PIXELS, remaining_pixels[0]) or getattr(source, "n_frames", 1) != 1
                    or source.mode in ("F", "I") or source.mode.startswith("I;")):
                return data
            remaining_pixels[0] -= pixels
            image = source
            if fmt == "PNG":
                alpha = "A" in source.getbands() or "transparency" in source.info
                image = source.convert("RGBA" if alpha else "RGB")
                if alpha:
                    image.info.pop("transparency", None)
            edge = profile.seal_edge if _SEAL.fullmatch(name) else profile.picture_edge
            original_width = image.width
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            metadata = {key: source.info[key] for key in ("icc_profile", "exif") if source.info.get(key)}
            if "dpi" in source.info:
                scale = image.width / original_width
                metadata["dpi"] = tuple(max(1, round(dpi * scale)) for dpi in source.info["dpi"])
            if fmt == "PNG" and profile.colors:
                image = _indexed_png(image, profile.colors)
            settings = {"compress_level": 8} if fmt == "PNG" else {"quality": profile.jpeg_quality, "optimize": True}
            buffer = BytesIO()
            image.save(buffer, format=fmt, **metadata, **settings)
            candidate = buffer.getvalue()
    except (OSError, ValueError, TypeError, OverflowError, SyntaxError, Image.DecompressionBombError):
        # Preserve unsupported or damaged original media exactly as Word received it.
        return data
    return candidate if len(candidate) < len(data) else data


def _compressed_copy(source, profile):
    output = BytesIO()
    # Bound decoding work even for small archives with many huge solid-color images.
    remaining_pixels = [128_000_000]
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as result:
        result.comment = source.comment
        for item in source.infolist():
            # ZipFile updates the destination ZipInfo in place. The source also
            # supplies later quality passes and must keep its own member offsets.
            dest = copy(item)
            dest.compress_type = ZIP_DEFLATED
            if remaining_pixels[0] and _RASTER.fullmatch(item.filename) and item.file_size <= 32 << 20:
                result.writestr(dest, _compress_image(source.read(item), item.filename, profile, remaining_pixels))
            else:
                with source.open(item) as original, result.open(dest, "w") as target:
                    copyfileobj(original, target)
    return output.getvalue()


def fit_word_file(stamped, quality="high", max_kb=None):
    """Accept the validated output of stamp_docx_many and return a complete DOCX."""
    validate_quality(quality, max_kb)
    limit = max_kb * 1024 if max_kb is not None else None
    if quality == "high" and (limit is None or len(stamped) <= limit):
        return stamped
    start = 2 if quality == "compact" else 0
    best = stamped
    with ZipFile(BytesIO(stamped)) as source:
        for profile in _PROFILES[start:]:
            candidate = _compressed_copy(source, profile)
            if len(candidate) < len(best):
                best = candidate
            if limit is None or len(best) <= limit:
                return best
    raise ValueError(f"Word 文件超过 {max_kb} KB，压缩后仍需 {ceil(len(best) / 1024)} KB。请提高上限或拆分文档。")
