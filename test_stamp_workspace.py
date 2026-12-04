import json
import unittest
from io import BytesIO
from unittest.mock import patch

from stamp_quality import export_options
from stamp_workspace import Stamp, StampPages, query_fields, read_stamp_list, stamp_parameters


class StampWorkspaceTests(unittest.TestCase):
    def test_manual_position_requires_a_page_and_two_finite_coordinates(self):
        query = "company=Example&angle=-6.5&page=2&x=0.25&y=0.75"
        self.assertEqual(stamp_parameters(query_fields(query), allow_position=True), Stamp("Example", -6.5, (2, .25, .75)))
        for invalid in ("page=2", "x=.5&y=.5", "page=2&x=nan&y=.5",
                        "page=0&x=.5&y=1", "angle=inf", "x=.5&x=.6&y=.5&page=2"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                stamp_parameters(query_fields("company=Example&" + invalid), allow_position=True)

    def test_single_stamp_query_accepts_format_position_and_all_style_fields(self):
        fields = query_fields("company=Example&style=horgos&uyghur=Alif&serial=000012&angle=-3.5"
                              "&page=2&x=.75&y=.5&format=pdf&font=sans&effect=distressed"
                              "&quality=standard&max_kb=200&limit_scope=file")
        self.assertEqual(fields.pop("format"), "pdf")
        self.assertEqual(export_options(fields, "pdf"), {"quality": "standard", "max_kb": 200, "limit_scope": "file"})
        self.assertEqual(stamp_parameters(fields, allow_position=True),
                         Stamp("Example", -3.5, (2, .75, .5), "horgos", "Alif", "000012", "sans", "distressed"))

    def test_size_limit_validation_and_default_scope(self):
        self.assertEqual(export_options({}, "docx"), {"quality": "high", "max_kb": None, "limit_scope": "file"})
        self.assertEqual(export_options({"max_kb": ""}, "png"), {"quality": "high", "max_kb": None, "limit_scope": "page"})
        for invalid in ("0", "-20", "1.2", "200k", "98305", "1e3"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                export_options({"max_kb": invalid}, "jpg")
        for query in ({"quality": "smallest"}, {"limit_scope": "page"}):
            with self.assertRaises(ValueError):
                export_options(query, "pdf")

    def test_multiple_marks_keep_order_and_binary_document_boundary(self):
        stamps = [dict(company="第一家公司", angle=-3, page=2, x=.2, y=.7),
                  dict(company="第二家公司", style="horgos", uyghur="قورغاس", serial="00128",
                       angle=8, page=1, x=.8, y=.3)]
        document = b"PK\x03\x04\xff\x00\n"
        body = json.dumps({"stamps": stamps}, ensure_ascii=False).encode() + b"\n" + document
        stream = BytesIO(body)
        marks, size = read_stamp_list(stream, len(body))
        self.assertEqual([mark.company for mark in marks], ["第一家公司", "第二家公司"])
        self.assertEqual([mark.position[0] for mark in marks], [2, 1])
        self.assertEqual((marks[0].style, marks[1].style, marks[1].uyghur, marks[1].serial),
                         ("auto", "horgos", "قورغاس", "00128"))
        self.assertEqual(stream.read(size), document)
        for invalid in ([], stamps * 51, [dict(company="其他公司")], [dict(stamps[0], page=True)],
                        [dict(stamps[0], style="missing")], [dict(stamps[1], serial=128)],
                        [dict(stamps[0], font=1)], [dict(stamps[0], effect="unavailable")]):
            header = json.dumps({"stamps": invalid}).encode() + b"\n"
            with self.subTest(count=len(invalid)), self.assertRaises(ValueError):
                read_stamp_list(BytesIO(header), len(header))

    @patch("seal_renderer.render_seal")
    @patch("stamp_export.export_document")
    def test_image_and_pdf_use_all_confirmed_stamps_even_on_pages_without_word_anchors(self, export, seal):
        document = b"original"
        marks = [Stamp("甲公司", 4, (2, .7, .3)), Stamp("甲公司", -3, (1, .5, .6), "horgos", "قورغاس", "00128"),
                 Stamp("甲公司", 0, (1, .2, .8)), Stamp("甲公司", 6, (2, .6, .3), "horgos", "قورغاس", "00129"),
                 Stamp("甲公司", 4, (2, .7, .3), font="sans"),
                 Stamp("甲公司", 4, (2, .7, .3), effect="grain")]
        images = (b"generic", b"first-number", b"generic", b"second-number", b"black-type", b"grain")
        expected = [dict(page=m.position[0], x=m.position[1], y=m.position[2], angle=m.angle, png=png)
                    for m, png in zip(marks, images, strict=True)]
        for fmt in ("jpg", "png", "pdf"):
            with self.subTest(fmt=fmt):
                seal.side_effect = tuple(dict.fromkeys(images))
                export.return_value = (b"exported", "application/zip" if fmt != "pdf" else "application/pdf")
                self.assertEqual(StampPages().export(3, document, marks, fmt), export.return_value)
                export.assert_called_once_with(document, fmt, stamps=expected, quality="high", max_kb=None, limit_scope="page")
                self.assertEqual(seal.call_count, 5)
                export.reset_mock()
                seal.reset_mock()

    @patch("docx_pages.render_docx_pages")
    def test_download_uses_confirmed_document_and_page_geometry(self, render):
        # A blank page can be displayed even when it has no usable Word anchor.
        render.return_value = [
            dict(widthMm=210, heightMm=297, paragraph=None, offset=None, png=b"first"),
            dict(widthMm=297, heightMm=210, paragraph=5, offset=32, png=b"second"),
        ]
        pages = StampPages()
        preview = pages.preview(7, b"original")["pages"]
        self.assertFalse(preview[0]["canPlace"])
        self.assertEqual(preview[1]["image"], "data:image/png;base64,c2Vjb25k")
        self.assertNotIn("paragraph", preview[1])
        position = (2, .5, .75)
        anchor, = pages.placements(7, b"original", [position])
        self.assertEqual(anchor, dict(widthMm=297, heightMm=210, paragraph=5, offset=32, x=.5, y=.75))
        with self.assertRaises(ValueError):
            pages.placements(7, b"original", [(1, .5, .75)])
        self.assertEqual(render.call_count, 1)
        pages.placements(7, b"revised", [position])
        pages.placements(8, b"original", [position])
        self.assertEqual(render.call_count, 3)
