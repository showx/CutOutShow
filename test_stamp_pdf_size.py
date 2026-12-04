from io import BytesIO
import math
import re
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
import pymupdf

from stamp_export import _overlay
from stamp_pdf_size import pdf_bytes


def sample_document():
    rng = np.random.default_rng(31)
    pixels = np.zeros((800, 800, 4), dtype=np.uint8)
    pixels[:, :, :3] = [240, 32, 40]
    alpha = Image.new("L", (800, 800))
    draw = ImageDraw.Draw(alpha)
    draw.ellipse((37, 37, 762, 762), outline=208, width=38)
    draw.ellipse((300, 300, 499, 499), fill=210)
    pixels[:, :, 3] = (np.asarray(alpha) * rng.uniform(.65, 1, alpha.size)).astype(np.uint8)
    buf = BytesIO()
    Image.fromarray(pixels).save(buf, "PNG")
    with pymupdf.open() as pdf:
        for n in range(2):
            page = pdf.new_page(width=400, height=300)
            page.draw_rect(page.rect, color=None, fill=(.62, .82, .9))
            page.insert_text((24, 26), f"Searchable text on page {n + 1}")
        # Reuse the same transparent image through nested, rotated PDF forms.
        _overlay(pdf, [dict(page=1, x=.73, y=.61, angle=-23, png=buf.getvalue()),
                       dict(page=2, x=.24, y=.52, angle=51, png=buf.getvalue())])
        return pdf.tobytes(garbage=3, deflate=True)


def colors(page):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5))
    return np.asarray(Image.frombytes("RGB", (pix.width, pix.height), pix.samples)).astype(int)


class PDFSizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = sample_document()

    def test_caps_apply_to_the_complete_pdf_and_preserve_text_and_transparency(self):
        with pymupdf.open(stream=self.original, filetype="pdf") as pdf:
            high = pdf_bytes(pdf)
            normal = pdf_bytes(pdf, "standard")
            compact = pdf_bytes(pdf, "compact")
            self.assertLess(len(normal), len(high))
            self.assertLess(len(compact), len(normal))
            cap = math.ceil(len(compact) / 1024)
            limited = pdf_bytes(pdf, "high", cap)
            self.assertLessEqual(len(limited), cap * 1024)
            with pymupdf.open(stream=limited, filetype="pdf") as result:
                self.assertEqual(len(result), len(pdf))
                for source, page in zip(pdf, result):
                    self.assertEqual(page.get_text(), source.get_text())
                    self.assertEqual(page.rect, source.rect)
                    a, b = colors(source), colors(page)
                    red_a, red_b = a[:, :, 0] - a[:, :, 1], b[:, :, 0] - b[:, :, 1]
                    ink_a, ink_b = red_a > 25, red_b > 25
                    np.testing.assert_allclose(np.mean(np.nonzero(ink_a), axis=1),
                                               np.mean(np.nonzero(ink_b), axis=1), atol=1.2)
                    self.assertGreater(np.corrcoef(red_a[ink_a | ink_b], red_b[ink_a | ink_b])[0, 1], .7)
                    # Paper under the transparent region still shows through.
                    y, x = np.mean(np.nonzero(ink_a), axis=1).astype(int)
                    np.testing.assert_array_equal(b[y, x + 42], a[y, x + 42])
                    for _, smask, w, h, *_ in page.get_images(full=True):
                        self.assertGreater(smask, 0)
                        self.assertEqual(result.xref_get_key(smask, "Width"), ("int", str(w)))
                        self.assertEqual(result.xref_get_key(smask, "Height"), ("int", str(h)))

    def test_unreachable_limit_reports_an_attainable_size(self):
        with pymupdf.open(stream=self.original, filetype="pdf") as pdf:
            with self.assertRaisesRegex(ValueError, "本次压缩后最小") as message:
                pdf_bytes(pdf, "compact", 1)
            reported = int(re.search(r"最小为 (\d+) KB", str(message.exception))[1])
            self.assertGreater(reported, 1)
            self.assertLessEqual(len(pdf_bytes(pdf, "compact", reported)), reported * 1024)

    def test_text_only_document_retains_all_text(self):
        with pymupdf.open() as pdf:
            for n in range(12):
                page = pdf.new_page()
                page.insert_text((24, 24), f"Vector text only on page {n}")
            result = pdf_bytes(pdf, "compact")
            with pymupdf.open(stream=result, filetype="pdf") as saved:
                self.assertEqual([p.get_text() for p in saved], [p.get_text() for p in pdf])
            with self.assertRaisesRegex(ValueError, "整份 PDF"):
                pdf_bytes(pdf, "high", 1)

    def test_existing_office_jpeg_and_alpha_shrink_when_native_rewriter_skips_it(self):
        with pymupdf.open(stream=self.original, filetype="pdf") as pdf:
            xref = pdf[0].get_images()[0][0]
            jpeg = pymupdf.Pixmap(pdf, xref).tobytes("jpeg", jpg_quality=86)
            pdf.update_stream(xref, jpeg, compress=False)
            pdf.xref_set_key(xref, "Filter", "/DCTDecode")
            pdf.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
            pdf.xref_set_key(xref, "DecodeParms", "null")
            with patch.object(pymupdf.Document, "rewrite_images", return_value=None):
                result = pdf_bytes(pdf, "standard")
            with pymupdf.open(stream=result, filetype="pdf") as saved:
                _, mask, width, height, *_ = saved[0].get_images()[0]
                self.assertGreater(mask, 0)
                self.assertLess(width, 330)
                self.assertEqual(saved.xref_get_key(mask, "Height"), ("int", str(height)))
                self.assertEqual(saved[1].get_text(), pdf[1].get_text())

    def test_oversized_media_is_preserved_without_decoding(self):
        with (pymupdf.open(stream=self.original, filetype="pdf") as pdf,
              patch("stamp_pdf_size._MAX_IMAGE_PIXELS", 100),
              patch.object(pymupdf.Document, "rewrite_images", side_effect=AssertionError("decoded image")),
              patch("stamp_pdf_size.Image.open", side_effect=AssertionError("decoded image"))):
            original_mask = pdf[0].get_images()[0][1]
            mask_stream = pdf.xref_stream_raw(original_mask)
            result = pdf_bytes(pdf, "compact")
            with pymupdf.open(stream=result, filetype="pdf") as saved:
                _, mask, width, *_ = saved[0].get_images()[0]
                self.assertEqual(width, 800)
                self.assertEqual(saved.xref_stream_raw(mask), mask_stream)
