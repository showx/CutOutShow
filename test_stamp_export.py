"""Physical placement, appearance and contents of stamps exported to PDF, JPG and PNG."""
from io import BytesIO
from contextlib import nullcontext
import math
import os
import re
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np
from PIL import Image, ImageDraw
import pymupdf

from stamp_export import _overlay, _page_pixels, export_document
from test_word_stamp import package
from word_stamp import stamp_docx


def two_color_seal(*, reverse=False):
    seal = Image.new("RGBA", (200, 100))
    draw = ImageDraw.Draw(seal)
    left, right = ("blue", "red") if reverse else ("red", "blue")
    draw.rectangle((0, 12, 84, 87), fill=left)
    draw.rectangle((115, 12, 199, 87), fill=right)
    out = BytesIO()
    seal.save(out, "PNG")
    return out.getvalue()


def red_blue(image):
    rgb = np.asarray(image.convert("RGB"))
    r, g, b = rgb.transpose(2, 0, 1)
    return (r > 175) & (g < 75) & (b < 75), (b > 175) & (r < 75) & (g < 75)


def centers(image):
    result = []
    for color in red_blue(image):
        y, x = np.nonzero(color)
        if not len(x):
            raise AssertionError("缺少预期的示例印迹")
        result.append((x.mean(), y.mean()))
    return np.array(result)


class StampExportTests(TestCase):
    def document_with_photo(self):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        rng = np.random.default_rng(45)
        photo = BytesIO()
        Image.fromarray(rng.integers(0, 255, size=(150, 190, 3), dtype=np.uint8)).save(photo, "PNG")
        for number in range(3):
            page = doc.new_page(width=320, height=440)
            page.insert_text((16, 34), f"Page {number + 1}. Signed original.", fontsize=10)
            if number == 1:
                page.insert_image(pymupdf.Rect(0, 60, 310, 340), stream=photo.getvalue())
                page.draw_circle((125, 380), 24, color=(.9, .06, .11), width=4)
        return doc

    def export_pages(self, doc, fmt="jpg", **options):
        with patch("stamp_export.paginated_pdf", return_value=nullcontext((doc, {}))):
            return export_document(b"test", fmt, **options)

    def test_quality_presets_and_high_default_encoding(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=300)
            page.insert_text((10, 40), "A document with legible text")
            baseline = _page_pixels(page, 200)
            for fmt in ("jpg", "png"):
                content, _ = self.export_pages(doc, fmt)
                self.assertEqual(content, baseline.tobytes(fmt, jpg_quality=95))
                for quality, dpi in [("high", 200), ("standard", 150), ("compact", 120)]:
                    data, _ = self.export_pages(doc, fmt, quality=quality)
                    with Image.open(BytesIO(data)) as image:
                        self.assertAlmostEqual(image.info["dpi"][0], dpi, delta=.1)

    def test_each_image_honors_its_actual_cap_and_keeps_text_and_seal(self):
        doc = self.document_with_photo()
        for fmt, cap in [("png", 80), ("jpg", 128)]:
            data, mime = self.export_pages(doc, fmt, max_kb=cap)
            self.assertEqual(mime, "application/zip")
            with ZipFile(BytesIO(data)) as archive:
                self.assertEqual(len(archive.infolist()), 3)
                for member in archive.infolist():
                    self.assertLessEqual(member.file_size, cap * 1024)
                    with Image.open(BytesIO(archive.read(member))) as im:
                        self.assertGreaterEqual(im.info["dpi"][0], 95.9)
                        pix = np.asarray(im.convert("RGB"))
                        self.assertLess(pix[:im.height//8].min(), 80)
                        if member.filename == "第002页." + fmt:
                            red, _ = red_blue(im.crop((0, int(im.height*.8), im.width, im.height)))
                            self.assertTrue(red.any())
                            self.assertEqual(im.convert("RGB").getpixel((0, 0)), (255, 255, 255))

    def test_whole_zip_limit_includes_headers_and_complex_page_receives_more(self):
        doc = self.document_with_photo()
        for fmt, cap in [("jpg", 160), ("png", 90)]:
            data, mime = self.export_pages(doc, fmt, max_kb=cap, limit_scope="file")
            self.assertEqual(mime, "application/zip")
            self.assertLessEqual(len(data), cap * 1024)
            with ZipFile(BytesIO(data)) as archive:
                sizes = [member.file_size for member in archive.infolist()]
                self.assertEqual(len(sizes), 3)
                self.assertGreater(sizes[1], sum(sizes) / 2)
                self.assertLess(sum(sizes), len(data))

    def test_too_small_limits_report_page_or_entire_archive(self):
        doc = self.document_with_photo()
        with self.assertRaisesRegex(ValueError, r"第 2 页.*KB") as failed:
            self.export_pages(doc, "png", max_kb=8)
        suggested = int(re.search(r"至少 (\d+) KB", str(failed.exception))[1])
        data, _ = self.export_pages(doc, "png", max_kb=suggested)
        with ZipFile(BytesIO(data)) as archive:
            self.assertLessEqual(max(member.file_size for member in archive.infolist()), suggested * 1024)
        with self.assertRaisesRegex(ValueError, r"整个 ZIP.*KB"):
            self.export_pages(doc, "jpg", max_kb=2, limit_scope="file")

    def test_invalid_image_settings_are_rejected_before_pagination(self):
        with patch("stamp_export.paginated_pdf", side_effect=AssertionError("unexpected pagination")):
            for args in [{"quality": []}, {"quality": "fine"}, {"max_kb": True}, {"max_kb": 0},
                         {"max_kb": "20"}, {"max_kb": 98305}, {"limit_scope": "document"}]:
                with self.subTest(args=args), self.assertRaises(ValueError):
                    export_document(b"", **args)

    def test_arbitrary_clockwise_angle_preserves_center_aspect_and_physical_size(self):
        with pymupdf.open() as doc:
            doc.new_page(width=420, height=320).set_rotation(90)
            _overlay(doc, [{"png": two_color_seal(), "page": 1, "x": .3, "y": .7, "angle": 38.5}])
            page = doc[0]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            red, blue = centers(image)
            np.testing.assert_allclose((red + blue) / 2, [.3 * pix.width, .7 * pix.height], atol=1.5)
            self.assertAlmostEqual(math.degrees(math.atan2(*(blue - red)[::-1])), 38.5, delta=0.6)
            expected_distance = (115 / 200) * (40 * 72 / 25.4) * 2
            self.assertAlmostEqual(np.linalg.norm(blue - red), expected_distance, delta=1.7)

    def test_reject_invalid_confirmed_page(self):
        with pymupdf.open() as doc:
            doc.new_page()
            with self.assertRaisesRegex(ValueError, "页码"):
                _overlay(doc, [{"png": two_color_seal(), "page": 2, "x": .5, "y": .5}])

    @skipUnless(os.getenv("CUTOUT_TEST_OFFICE"), "requires an installed Word pagination engine")
    def test_three_manual_stamps_in_searchable_pdf_and_ordered_zip_including_unstamped_page(self):
        body = ('<w:p><w:r><w:t>First page</w:t><w:br w:type="page"/><w:t>Second page</w:t>'
                '<w:br w:type="page"/><w:t>Third page</w:t></w:r></w:p>')
        data = package(body)
        seal = two_color_seal()
        stamps = [dict(png=seal, page=1, x=.24, y=.4, angle=29),
                  dict(png=two_color_seal(reverse=True), page=1, x=.73, y=.66, angle=-55),
                  dict(png=seal, page=3, x=.42, y=.75, angle=170)]
        pdf_bytes, mime = export_document(data, "pdf", stamps=stamps)
        self.assertEqual(mime, "application/pdf")
        for fmt, expected_format in [("jpg", "JPEG"), ("png", "PNG")]:
            pages_zip, mime = export_document(data, fmt, stamps=stamps)
            self.assertEqual(mime, "application/zip")
            with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf, ZipFile(BytesIO(pages_zip)) as archive:
                self.assertEqual(len(pdf), 3)
                self.assertEqual(archive.namelist(), [f"第{n:03d}页.{fmt}" for n in range(1, 4)])
                for i, page in enumerate(pdf):
                    self.assertIn(["First", "Second", "Third"][i], page.get_text())
                    pix = page.get_pixmap(dpi=100)
                    pdf_image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    with Image.open(BytesIO(archive.read(archive.namelist()[i]))) as image:
                        self.assertEqual(image.format, expected_format)
                        self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
                        self.assertAlmostEqual(image.info["dpi"][0], 200, delta=.1)
                        image = image.resize(pdf_image.size)
                        placements = [s for s in stamps if s["page"] == i + 1]
                        if not placements:
                            self.assertFalse(any(mask.any() for mask in red_blue(pdf_image)))
                            self.assertFalse(any(mask.any() for mask in red_blue(image)))
                        for stamp in placements:
                            cx, cy = stamp["x"] * pix.width, stamp["y"] * pix.height
                            region = (round(cx)-100, round(cy)-100, round(cx)+100, round(cy)+100)
                            raster_centers = centers(image.crop(region))
                            pdf_centers = centers(pdf_image.crop(region))
                            np.testing.assert_allclose(raster_centers, pdf_centers, atol=1.5)
                            np.testing.assert_allclose(pdf_centers.mean(axis=0), [100, 100], atol=2)
                            direction = math.radians(stamp["angle"])
                            expected = np.array([math.cos(direction), math.sin(direction)])
                            if stamp["png"] != seal:
                                expected *= -1
                            observed = pdf_centers[1] - pdf_centers[0]
                            np.testing.assert_allclose(observed / np.linalg.norm(observed), expected, atol=.03)

    @skipUnless(os.getenv("CUTOUT_TEST_OFFICE"), "requires an installed Word pagination engine")
    def test_auto_stamped_word_exports_searchable_pdf_and_single_page_images(self):
        original = package("<w:p><w:r><w:t>Signatory Example Company</w:t></w:r></w:p>")
        stamped = stamp_docx(original, "Example Company", two_color_seal(), angle=15)
        data, mime = export_document(stamped, "pdf")
        self.assertEqual(mime, "application/pdf")
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            self.assertEqual(len(pdf), 1)
            self.assertIn("Company", pdf[0].get_text())
            pix = pdf[0].get_pixmap()
            centers(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        for format_args, expected_mime, expected_format in [((), "image/jpeg", "JPEG"), (("png",), "image/png", "PNG")]:
            data, mime = export_document(stamped, *format_args)
            self.assertEqual(mime, expected_mime)
            with Image.open(BytesIO(data)) as image:
                self.assertEqual(image.format, expected_format)
                self.assertEqual(image.mode, "RGB")
                self.assertAlmostEqual(image.info["dpi"][0], 200, delta=.1)
                centers(image)
