from io import BytesIO
import os
from pathlib import Path
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree as ET
import numpy as np
from PIL import Image

import docx_pages as pages
from test_word_stamp import package, paragraph, stamp_image
from word_stamp import MAIN, MAIN_RELS, NS, R, RELS, W, stamp_docx


class DocxPagesTests(TestCase):
    def test_cleaned_copy_keeps_text_and_removes_external_parts(self):
        body = ('<w:p><w:fldSimple w:instr="example"><w:r><w:t>已显示的结果</w:t></w:r></w:fldSimple>'
                f'<w:hyperlink xmlns:r="{R}" r:id="extern"><w:r><w:t>显示名称</w:t></w:r></w:hyperlink></w:p>')
        original = package(body, {MAIN_RELS: f'<Relationships xmlns="{RELS}"><Relationship Id="extern" '
                                  f'Type="{R}/hyperlink" Target="https://example.invalid/" TargetMode="External"/>'
                                  '</Relationships>', 'customXml/item1.xml': '<unneeded/>'})
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "preview.docx"
            pages._clean_copy(original, path)
            with ZipFile(path) as z:
                doc = ET.fromstring(z.read(MAIN))
                self.assertEqual("".join(doc.xpath("//w:t/text()", namespaces=NS)), "已显示的结果显示名称")
                self.assertEqual(doc.xpath("//w:fldSimple", namespaces=NS), [])
                self.assertNotIn("customXml/item1.xml", z.namelist())
                self.assertNotIn(b"example.invalid", b" ".join(z.read(n) for n in z.namelist()))

    def test_unsupported_visible_object_has_an_actionable_error(self):
        with tempfile.TemporaryDirectory() as temp, self.assertRaisesRegex(ValueError, "转换为内嵌图片"):
            pages._clean_copy(package("<w:p><w:r><w:pict/></w:r></w:p>"), Path(temp) / "preview.docx")

    def test_compatibility_choice_uses_original_paragraph_indices_and_retains_page_fields(self):
        branch = (f'<mc:AlternateContent xmlns:mc="{pages._MC}"><mc:Choice Requires="alternate">'
                  + paragraph("另一版内容") + "</mc:Choice><mc:Fallback>" + paragraph("显示的内容")
                  + "</mc:Fallback></mc:AlternateContent>")
        field = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PA</w:instrText></w:r>'
                 '<w:r><w:instrText>GE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
                 '<w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "preview.docx"
            settings = f'<w:settings xmlns:w="{W}"><!-- note --><?example ok?><w:compat/></w:settings>'
            pages._clean_copy(package(branch + field, {"word/settings.xml": settings}), path)
            with ZipFile(path) as z:
                doc = ET.fromstring(z.read(MAIN))
                self.assertEqual(doc.xpath("//w:bookmarkStart/@w:name", namespaces=NS), ["CXp1o0", "CXp2o0"])
                self.assertEqual("".join(doc.xpath("//w:instrText/text()", namespaces=NS)).strip(), "PAGE")
                self.assertIn(b"compat", z.read("word/settings.xml"))

    def test_bookmarks_keep_source_character_offsets_across_break_and_long_runs(self):
        long_text = "丁" * 270
        body = '<w:p><w:r><w:t>甲乙</w:t><w:br w:type="page"/><w:t>' + long_text + "</w:t></w:r></w:p>"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "preview.docx"
            pages._clean_copy(package(paragraph("引言") + body), path)
            with ZipFile(path) as z:
                doc = ET.fromstring(z.read(MAIN))
                names = doc.xpath("//w:bookmarkStart/@w:name", namespaces=NS)
                self.assertEqual(names, ["CXp0o0", "CXp1o0", "CXp1o4", "CXp1o100", "CXp1o196"])
                self.assertEqual("".join(doc.xpath("//w:t/text()", namespaces=NS)), "引言甲乙" + long_text)

    def test_excess_page_count_rejected_before_any_image_is_drawn(self):
        import pymupdf

        def produce(folder):
            with pymupdf.open() as pdf:
                for _ in range(3):
                    pdf.new_page()
                pdf.save(folder / "preview.pdf")

        with patch.object(pages, "_convert", produce), patch.object(pages, "MAX_PAGES", 2), self.assertRaisesRegex(ValueError, "2 页"):
            pages.render_docx_pages(package(paragraph("三页")))

    def test_office_work_directory_released_before_export_uses_page_objects(self):
        import pymupdf

        folders = []

        def produce(folder):
            folders.append(folder)
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((40, 40), "Page one")
                pdf.save(folder / "preview.pdf")

        with patch.object(pages, "_convert", produce):
            with pages.paginated_pdf(package(paragraph("正文"))) as (pdf, _):
                self.assertFalse(folders[0].exists())
                self.assertIn("Page one", pdf[0].get_text())
                self.assertGreater(len(pdf[0].get_pixmap().tobytes("jpeg")), 0)

    @skipUnless(os.getenv("CUTOUT_TEST_OFFICE"), "requires an installed Word pagination engine")
    def test_real_office_returns_clickable_second_page_anchor_and_embedded_picture(self):
        source = package('<w:p><w:r><w:t>Company</w:t><w:br w:type="page"/><w:t>Page two</w:t></w:r></w:p>'
                         '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/></w:sectPr>')
        document = stamp_docx(source, "Company", stamp_image())
        result = pages.render_docx_pages(document)
        self.assertEqual(len(result), 2)
        self.assertEqual([(p["paragraph"], p["offset"]) for p in result], [(0, 0), (0, 9)])
        self.assertAlmostEqual(result[1]["widthMm"], 215.9, delta=0.15)
        self.assertAlmostEqual(result[1]["heightMm"], 279.4, delta=0.15)
        with Image.open(BytesIO(result[0]["png"])) as first:
            rgb = np.asarray(first.convert("RGB"))
            self.assertTrue(np.any((rgb[:, :, 0] > 180) & (rgb[:, :, 1] < 80) & (rgb[:, :, 2] < 80)))

