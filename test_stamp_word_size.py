from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile

import numpy as np
from PIL import Image

from stamp_word_size import fit_word_file
from test_word_stamp import package, paragraph
from word_stamp import MAIN, MAIN_RELS, stamp_docx


class WordExportSizeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        y, x = np.ogrid[:800, :800]
        circle = (x - 400) ** 2 + (y - 400) ** 2
        ink = np.random.default_rng(4).integers(70, 240, (800, 800), dtype=np.uint8)
        seal = Image.new("RGBA", (800, 800), (220, 15, 32, 0))
        seal.putalpha(Image.fromarray(np.where((circle < 390 ** 2) & (circle > 260 ** 2), ink, 0)))
        raw = BytesIO()
        seal.save(raw, "PNG")
        cls.document = stamp_docx(package(paragraph("签章单位：样例公司")), "样例公司", raw.getvalue())

    def test_quality_and_limit_preserve_native_text_anchor_and_transparency(self):
        self.assertIs(fit_word_file(self.document), self.document)
        self.assertIs(fit_word_file(self.document, "high", 2000), self.document)
        standard = fit_word_file(self.document, "standard")
        compact = fit_word_file(self.document, "compact")
        capped = fit_word_file(self.document, "high", 50)
        self.assertLess(len(standard), len(self.document))
        self.assertLess(len(compact), len(standard))
        self.assertLessEqual(len(capped), 50 * 1024)
        with ZipFile(BytesIO(self.document)) as before, ZipFile(BytesIO(capped)) as after:
            self.assertEqual(before.namelist(), after.namelist())
            self.assertEqual(before.read(MAIN), after.read(MAIN))
            self.assertEqual(before.read(MAIN_RELS), after.read(MAIN_RELS))
            media = next(name for name in after.namelist() if name.startswith("word/media/company-seal-"))
            with Image.open(BytesIO(after.read(media))) as image:
                rgba = image.convert("RGBA")
                self.assertEqual(rgba.getpixel((0, 0))[3], 0)
                self.assertGreater(rgba.getpixel((rgba.width // 2, rgba.height // 10))[3], 30)

    def test_impossible_limit_reports_whole_word_size(self):
        with self.assertRaisesRegex(ValueError, r"1 KB.*仍需 \d+ KB"):
            fit_word_file(self.document, max_kb=1)

    def test_existing_jpeg_keeps_physical_size_and_other_parts_survive(self):
        raw = BytesIO()
        pixels = np.random.default_rng(2).integers(0, 256, (120, 2880, 3), dtype=np.uint8)
        Image.fromarray(pixels).save(raw, "JPEG", quality=97, dpi=(240, 240))
        media = "word/media/picture.jpg"
        extra = "customXml/item1.xml"
        original = package(paragraph("说明"), {media: raw.getvalue(), extra: b"<example/>"})
        with ZipFile(BytesIO(fit_word_file(original, "compact"))) as result:
            self.assertEqual(result.read(extra), b"<example/>")
            with Image.open(BytesIO(result.read(media))) as photo:
                self.assertEqual(photo.size, (1440, 60))
                self.assertEqual(photo.info["dpi"], (120, 120))
