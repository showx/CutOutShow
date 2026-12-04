"""Export a stamped document without flattening its PDF text or reflowing manual stamps."""

from io import BytesIO
import math
from tempfile import TemporaryFile
from zipfile import ZIP_STORED, ZipFile

import pymupdf
from PIL import Image

from docx_pages import MAX_PDF_BYTES, paginated_pdf


_SEAL_WIDTH_PT = 40 * 72 / 25.4
_IMAGE_MIME = {"jpg": "image/jpeg", "png": "image/png"}
_PRESETS = {"high": (200, 95), "standard": (150, 88), "compact": (120, 78)}
_MIN_DPI = 96
_MIN_JPEG_QUALITY = 65
_MAX_EDGE = 4000


def _overlay(pdf, stamps):
    # A reusable PDF Form holds each original, transparent PNG. Page-space
    # transforms apply the requested rotations without resampling the seal.
    forms = {}
    with pymupdf.open() as artwork:
        # MuPDF caches the source object's xref range on its first transfer.
        # Finish the source PDF before placing the first company's seal.
        for png in dict.fromkeys(stamp["png"] for stamp in stamps):
            with Image.open(BytesIO(png), formats=["PNG"]) as seal:
                height = _SEAL_WIDTH_PT * seal.height / seal.width
            form = artwork.new_page(width=_SEAL_WIDTH_PT, height=height)
            form.insert_image(form.rect, stream=png)
            forms[png] = (form.number, height)
        for stamp in stamps:
            number, x, y = stamp["page"], stamp["x"], stamp["y"]
            angle = stamp.get("angle", 0)
            if type(number) is not int or not 1 <= number <= len(pdf):
                raise ValueError("导出的页码与预览不符，请重新选择盖章页。")
            if not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y, angle)):
                raise ValueError("印章坐标或角度无效。")
            if not (0 <= x <= 1 and 0 <= y <= 1 and -180 <= angle <= 180):
                raise ValueError("印章坐标或角度超出范围。")
            png = stamp["png"]
            source, height = forms[png]
            page = pdf[number - 1]
            # PDF placement methods operate in unrotated page coordinates.
            # Normalise any page-level rotation, preserving its visible contents.
            if page.rotation:
                page.remove_rotation()
            rect = page.rect
            cx, cy = rect.x0 + rect.width * x, rect.y0 + rect.height * y
            theta = math.radians(angle)
            c, s = abs(math.cos(theta)), abs(math.sin(theta))
            half_w = (_SEAL_WIDTH_PT * c + height * s) / 2
            half_h = (_SEAL_WIDTH_PT * s + height * c) / 2
            bounds = pymupdf.Rect(cx - half_w, cy - half_h, cx + half_w, cy + half_h)
            page.show_pdf_page(bounds, artwork, source, rotate=-angle, overlay=True)


def _page_pixels(page, dpi):
    scale = min(dpi / 72, _MAX_EDGE / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
    actual_dpi = max(1, round(scale * 72))
    pix.set_dpi(actual_dpi, actual_dpi)
    return pix


def _palette_png(image, sample, colors, dpi):
    # Reserve neutral text antialiasing and red ink alongside the page's own
    # colors, including when a large photograph dominates its histogram.
    reserved = [(255, 255, 255), (0, 0, 0), (64, 64, 64), (128, 128, 128),
                (192, 192, 192), (220, 30, 55), (247, 100, 116), (255, 176, 183)]
    chosen = sample.quantize(colors=colors - len(reserved), method=Image.Quantize.MEDIANCUT)
    rgb = chosen.getpalette()[:3 * (colors - len(reserved))]
    palette = Image.new("P", (1, 1))
    palette.putpalette(rgb + [v for entry in reserved for v in entry])
    indexed = image.quantize(palette=palette, dither=Image.Dither.NONE)
    output = BytesIO()
    indexed.save(output, format="PNG", bits=math.ceil(math.log2(colors)),
                 compress_level=6, dpi=(dpi, dpi))
    return output.getvalue()


def _encode_at_dpi(pix, fmt, quality, limit, *, minimum=False):
    # Preserve the original 200 dpi, quality-95 encoding verbatim on the
    # ordinary path. Only derive alternatives once a real encoding is too big.
    if fmt == "jpg":
        if minimum:
            return pix.tobytes("jpg", jpg_quality=_MIN_JPEG_QUALITY)
        initial = pix.tobytes("jpg", jpg_quality=quality)
        if limit is None or len(initial) <= limit:
            return initial
        best = pix.tobytes("jpg", jpg_quality=_MIN_JPEG_QUALITY)
        if len(best) > limit:
            return min((initial, best), key=len)
        low, high = _MIN_JPEG_QUALITY, quality
        while high - low > 2:
            mid = (low + high) // 2
            result = pix.tobytes("jpg", jpg_quality=mid)
            if len(result) <= limit:
                low, best = mid, result
            else:
                high = mid
        return best

    best = pix.tobytes("png")
    if not minimum and (limit is None or len(best) <= limit):
        return best
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples_mv)
    if not minimum and len(best) <= limit * 1.35:
        # A second lossless encoder can meet a narrow miss without reducing colors.
        output = BytesIO()
        image.save(output, format="PNG", compress_level=6, dpi=(pix.xres, pix.yres))
        if output.tell() < len(best):
            best = output.getvalue()
            if len(best) <= limit:
                return best
    sample = image if max(image.size) <= 320 else image.resize(
        (max(1, round(image.width * 320 / max(image.size))),
         max(1, round(image.height * 320 / max(image.size)))), Image.Resampling.NEAREST)
    choices = (32,) if minimum else (256, 64, 32)
    for colors in choices:
        result = _palette_png(image, sample, colors, pix.xres)
        if not minimum and len(result) <= limit:
            return result
        if len(result) < len(best):
            best = result
    return best


def _page_image(page, fmt, quality, limit=None, *, fallback=None):
    dpi, jpeg_quality = _PRESETS[quality]
    smallest = fallback
    actual_dpi = dpi + 1
    # Fixed reading resolutions make the suggested size reproducible. Pixel
    # art and PNG pages can be smaller at 150 dpi than at an adjacent scale.
    for requested in (dpi, 150, 120, _MIN_DPI):
        if requested >= actual_dpi:
            continue
        pix = _page_pixels(page, requested)
        actual_dpi = pix.xres
        result = _encode_at_dpi(pix, fmt, jpeg_quality, limit)
        del pix
        if limit is None or len(result) <= limit:
            return result
        if smallest is None or len(result) < len(smallest):
            smallest = result
        if actual_dpi <= _MIN_DPI:
            break
    if len(smallest) <= limit:
        return smallest
    kb = math.ceil(len(smallest) / 1024)
    raise ValueError(f"第 {page.number + 1} 页保留可读清晰度（最低尝试 {actual_dpi} DPI）仍需约 {kb} KB，"
                     f"请将大小上限调至至少 {kb} KB，或压缩原文中的大图。")


def _archive(names, images):
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_STORED) as archive:
        for name, image in zip(names, images, strict=True):
            if buffer.tell() + len(image) > MAX_PDF_BYTES:
                raise ValueError("导出文件超过 96 MB，请压缩图片或拆分文档。")
            archive.writestr(name, image)
    return buffer.getvalue()


def _file_limited_archive(pdf, names, fmt, quality, limit):
    # A seekable, stored ZIP has a 22-byte ending and two headers per member.
    overhead = 22 + sum(76 + 2 * len(name.encode("utf-8")) for name in names)
    image_budget = limit - overhead
    sizes = []
    total = 0
    with TemporaryFile() as original:
        with ZipFile(original, "w", compression=ZIP_STORED) as archive:
            for page, name in zip(pdf, names, strict=True):
                data = _page_image(page, fmt, quality)
                sizes.append(len(data))
                total += len(data)
                if total <= image_budget:
                    archive.writestr(name, data)
        if total <= image_budget and original.tell() <= limit:
            original.seek(0)
            return original.read()
    del data

    # Establish each page's readable lower bound first. Temporarily retain
    # only candidates that could still fit. No document-sized bitmap list is kept.
    minima = []
    minimum_total = 0
    with TemporaryFile() as candidates:
        for page, original_size in zip(pdf, sizes, strict=True):
            pix = _page_pixels(page, _MIN_DPI)
            smallest = _encode_at_dpi(pix, fmt, _MIN_JPEG_QUALITY, None, minimum=True)
            del pix
            if original_size < len(smallest):
                smallest = _page_image(page, fmt, quality)
            minima.append(len(smallest))
            minimum_total += len(smallest)
            if minimum_total <= image_budget:
                candidates.write(smallest)
            del smallest
        if minimum_total > image_budget:
            kb = math.ceil((minimum_total + overhead) / 1024)
            raise ValueError(f"保留所有页面的可读清晰度后，整个 ZIP 仍需约 {kb} KB，"
                             f"请将文件上限调至至少 {kb} KB，或压缩原文中的大图。")
        candidates.seek(0)
        available = image_budget - minimum_total
        remaining_weight = sum(sizes) - minimum_total

        def fitted_pages():
            nonlocal available, remaining_weight
            for page, size, minimum_size in zip(pdf, sizes, minima, strict=True):
                fallback = candidates.read(minimum_size)
                weight = size - minimum_size
                extra = available * weight // remaining_weight if remaining_weight else 0
                if extra:
                    data = _page_image(page, fmt, quality, minimum_size + extra, fallback=fallback)
                else:
                    data = fallback
                available -= len(data) - minimum_size
                remaining_weight -= weight
                yield data

        content = _archive(names, fitted_pages())
        if len(content) > limit:
            raise ValueError("ZIP 目录超过文件大小上限，请适当提高上限。")
        return content


def export_document(document, fmt="jpg", *, stamps=(), quality="high", max_kb=None, limit_scope="page"):
    """Return (bytes, MIME). Supply original Word + manual placements or an auto-stamped Word."""
    from stamp_quality import validate_quality

    if not isinstance(fmt, str) or (fmt != "pdf" and fmt not in _IMAGE_MIME):
        raise ValueError("请选择 JPG、PDF 或 PNG 格式。")
    validate_quality(quality, max_kb)
    if limit_scope not in ("page", "file"):
        raise ValueError("请选择每页图片或整个文件的大小上限。")
    limit = None if max_kb is None else max_kb * 1024
    with paginated_pdf(document, generated=not stamps) as (pdf, _anchors):
        if stamps:
            _overlay(pdf, stamps)
        if fmt == "pdf":
            from stamp_pdf_size import pdf_bytes

            content = pdf_bytes(pdf, quality=quality, max_kb=max_kb)
            mime = "application/pdf"
        elif len(pdf) == 1:
            content = _page_image(pdf[0], fmt, quality, limit)
            mime = _IMAGE_MIME[fmt]
        else:
            names = [f"第{n:03d}页.{fmt}" for n in range(1, len(pdf) + 1)]
            if limit_scope == "file" and limit is not None:
                content = _file_limited_archive(pdf, names, fmt, quality, limit)
            else:
                content = _archive(names, (_page_image(page, fmt, quality, limit) for page in pdf))
            mime = "application/zip"
        if len(content) > MAX_PDF_BYTES:
            raise ValueError("导出文件超过 96 MB，请压缩图片或拆分文档。")
        return content, mime
