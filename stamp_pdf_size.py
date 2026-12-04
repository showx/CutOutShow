"""Fit an office-generated PDF to a byte budget while keeping its text and page layout."""

from io import BytesIO
import math

import pymupdf
from PIL import Image

from stamp_quality import validate_quality


# Stop at 72 dpi for embedded photographs and ink. PDF text and paths keep
# their original resolution at every step. Each attempt starts with the source.
_IMAGE_SETTINGS = ((260, 92), (180, 82), (144, 74), (125, 68), (90, 54), (72, 42))
_FIRST_SETTING = {"high": 0, "standard": 1, "compact": 3}
_MAX_IMAGE_PIXELS = 24_000_000  # Same per-image budget as office pagination.
_MEDIA_ERRORS = (OSError, ValueError, RuntimeError, pymupdf.mupdf.FzErrorBase, Image.DecompressionBombError)


def _image_inventory(document):
    has_images = False
    native_ok = True
    for page in document:
        for image in page.get_image_info():
            has_images = True
            if image["width"] * image["height"] > _MAX_IMAGE_PIXELS:
                native_ok = False
        for _, mask, *_ in page.get_images(full=True):
            if mask:
                width = int(document.xref_get_key(mask, "Width")[1])
                height = int(document.xref_get_key(mask, "Height")[1])
                if width * height > _MAX_IMAGE_PIXELS:
                    native_ok = False
    return has_images, native_ok


def _resize_office_jpegs(document, dpi, jpeg_quality):
    # WPS can emit a JPEG with a separate alpha mask. MuPDF can elect to keep
    # that entire JPEG during rewriting even at 500+ dpi. Measure every use
    # of a shared picture, including rotated pictures and nested PDF forms.
    placements = {}
    for page in document:
        # Matching extents conservatively by pixel size avoids computing image
        # hashes, which would decode oversized or unsupported streams just to
        # inspect their placement. Equal-sized pictures keep the largest use.
        displayed = {}
        for image in page.get_image_info():
            size = image["width"], image["height"]
            a, b, c, d, _, _ = image["transform"]
            w, h = displayed.get(size, (0, 0))
            displayed[size] = max(w, math.hypot(a, b)), max(h, math.hypot(c, d))
        for xref, _, width, height, *_ in page.get_images(full=True):
            if width * height <= _MAX_IMAGE_PIXELS and (width, height) in displayed:
                w, h = placements.get(xref, (0, 0))
                used_w, used_h = displayed[width, height]
                placements[xref] = max(w, used_w), max(h, used_h)
    for xref, (width_pt, height_pt) in placements.items():
        if (document.xref_get_key(xref, "Filter") != ("name", "/DCTDecode")
                or document.xref_get_key(xref, "ColorSpace")[1] not in ("/DeviceGray", "/DeviceRGB")
                or document.xref_get_key(xref, "DecodeParms")[0] != "null"):
            continue
        try:
            with Image.open(BytesIO(document.xref_stream_raw(xref)), formats=["JPEG"]) as image:
                ratio = max(width_pt / image.width, height_pt / image.height) * dpi / 72
                if ratio >= 1 or image.mode not in ("L", "RGB") or image.width * image.height > _MAX_IMAGE_PIXELS:
                    continue
                size = max(1, math.ceil(image.width * ratio)), max(1, math.ceil(image.height * ratio))
                resized = image.resize(size, Image.Resampling.LANCZOS, reducing_gap=2)
            output = BytesIO()
            resized.save(output, format="JPEG", quality=jpeg_quality, optimize=True, subsampling=0)
        except _MEDIA_ERRORS:
            continue
        document.update_stream(xref, output.getvalue(), compress=False)
        document.xref_set_key(xref, "Filter", "/DCTDecode")
        document.xref_set_key(xref, "Width", str(size[0]))
        document.xref_set_key(xref, "Height", str(size[1]))


def _resize_soft_masks(document):
    # MuPDF rewrites the color images, including those nested in Form XObjects,
    # but can leave the original large grayscale transparency streams in place.
    masks = {}
    color_images = set()
    for page in document:
        for xref, mask, width, height, *_ in page.get_images(full=True):
            color_images.add(xref)
            if mask:
                w, h = masks.get(mask, (0, 0))
                masks[mask] = max(w, width), max(h, height)
    for mask, (target_width, target_height) in masks.items():
        if (mask in color_images or document.xref_get_key(mask, "BitsPerComponent") != ("int", "8")
                or document.xref_get_key(mask, "ColorSpace") != ("name", "/DeviceGray")):
            continue
        width = int(document.xref_get_key(mask, "Width")[1])
        height = int(document.xref_get_key(mask, "Height")[1])
        if width <= 0 or height <= 0 or width * height > _MAX_IMAGE_PIXELS:
            continue
        ratio = max(target_width / width, target_height / height)
        if ratio >= 1:
            continue
        try:
            samples = document.xref_stream(mask)
            if not samples or len(samples) != width * height:
                continue
            # Operate on the raw grayscale values to retain /Decode and /Matte.
            shape = (math.ceil(width * ratio), math.ceil(height * ratio))
            image = Image.frombytes("L", (width, height), samples).resize(shape, Image.Resampling.LANCZOS)
        except _MEDIA_ERRORS:
            continue
        document.update_stream(mask, image.tobytes())
        document.xref_set_key(mask, "Width", str(shape[0]))
        document.xref_set_key(mask, "Height", str(shape[1]))
        document.xref_set_key(mask, "DecodeParms", "null")


def pdf_bytes(pdf, quality="high", max_kb=None):
    """Return PDF bytes and raise ValueError if no tested setting meets the whole-file cap."""
    validate_quality(quality, max_kb)
    limit = None if max_kb is None else max_kb * 1024
    source = pdf.tobytes(garbage=3, deflate=True)
    if quality == "high" and (limit is None or len(source) <= limit):
        return source

    with pymupdf.open(stream=source, filetype="pdf") as working:
        best = min(source, working.tobytes(garbage=3, deflate=True, use_objstms=1), key=len)
        try:
            has_images, native_ok = _image_inventory(working)
        except _MEDIA_ERRORS:
            has_images, native_ok = False, False
    if quality == "high" and limit is not None and len(best) <= limit:
        return best

    if has_images:
        for dpi, jpeg_quality in _IMAGE_SETTINGS[_FIRST_SETTING[quality]:]:
            try:
                with pymupdf.open(stream=source, filetype="pdf") as working:
                    if native_ok:
                        working.rewrite_images(dpi_threshold=dpi + 1, dpi_target=dpi,
                                               quality=jpeg_quality, bitonal=False)
                    _resize_office_jpegs(working, dpi, jpeg_quality)
                    _resize_soft_masks(working)
                    encoded = working.tobytes(garbage=3, deflate=True, use_objstms=1)
            except _MEDIA_ERRORS:
                # Discard a partially rewritten document. The original remains
                # a valid candidate even if a codec cannot rewrite its media.
                native_ok = False
                continue
            if len(encoded) < len(best):
                best = encoded
            if limit is None or len(best) <= limit:
                return best
    if limit is not None and len(best) > limit:
        raise ValueError(f"整份 PDF 的上限为 {max_kb} KB，本次压缩后最小为 {math.ceil(len(best) / 1024)} KB。"
                         "请提高上限或减少文档中的图片。")
    return best
