"""Regression tests for stamps in formatted Word text and signature tables."""

from io import BytesIO
from unittest import TestCase
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET
from PIL import Image

from word_stamp import A, CONTENT_TYPES, MAIN, MAIN_RELS, NS, R, RELS, TYPES, W, stamp_docx, stamp_docx_many


def package(body, extra=None):
    original = BytesIO()
    with ZipFile(original, "w", ZIP_DEFLATED) as z:
        z.writestr(MAIN, f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')
        z.writestr(CONTENT_TYPES, f'<Types xmlns="{TYPES}"><Override PartName="/{MAIN}" '
                   'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        for path, content in (extra or {}).items():
            z.writestr(path, content)
    return original.getvalue()


def paragraph(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def stamp_image():
    buffer = BytesIO()
    Image.new("RGBA", (100, 95), "red").save(buffer, format="PNG")
    return buffer.getvalue()


class StampDocxTests(TestCase):
    def test_batch_stamps_use_original_offsets_and_list_stacking_order(self):
        paragraph_text = "验收资料签字区域"
        original = package(paragraph(paragraph_text) + '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
                           + paragraph("第二页交接"))
        ink = stamp_image()
        base = dict(widthMm=210, heightMm=297, x=.5, y=.5)
        positions = [(0, 5), (0, 1), (0, 5), (2, 0)]
        stamps = [{"company": f"第{i}公司", "stamp_png": ink, "angle": 0 if i < 3 else -7,
                   "placement": {**base, "paragraph": para, "offset": offset}}
                  for i, (para, offset) in enumerate(positions)]
        with ZipFile(BytesIO(stamp_docx_many(original, stamps))) as z:
            self.assertEqual(len([n for n in z.namelist() if n.startswith("word/media/")]), 1)
            root = ET.fromstring(z.read(MAIN))
            paragraphs = root.xpath("//w:p", namespaces=NS)
            seen = {}
            ids = set()
            for number, p in enumerate(paragraphs):
                char_index = 0
                for node in p.xpath(".//w:t | .//wp:anchor", namespaces=NS):
                    if node.tag == f"{{{W}}}t":
                        char_index += len(node.text or "")
                        continue
                    props = node.find("wp:docPr", NS)
                    ids.add(props.get("id"))
                    seen[props.get("descr")] = number, char_index, int(node.get("relativeHeight"))
            self.assertEqual(len(ids), 4)
            self.assertEqual([seen[f"第{i}公司公章"][:2] for i in range(4)], positions)
            heights = [seen[f"第{i}公司公章"][2] for i in range(4)]
            self.assertTrue(all(front - back >= 1024 for back, front in zip(heights, heights[1:])))
            self.assertEqual("".join(paragraphs[0].xpath(".//w:t/text()", namespaces=NS)), paragraph_text)

    def test_batch_keeps_distinct_images_and_baked_rotation_variants(self):
        original = package(paragraph("乙方：蓝色公司") + paragraph("手动位置"))
        red = stamp_image()
        output = BytesIO()
        Image.new("RGBA", (120, 100), "blue").save(output, "PNG")
        blue = output.getvalue()
        source = dict(paragraph=1, offset=1, x=.3, y=.6, widthMm=210, heightMm=297)
        stamps = [{"company": "蓝色公司", "stamp_png": blue, "angle": -6.5},
                  {"company": "红色公司", "stamp_png": red, "angle": 12.5, "placement": source},
                  {"company": "红色公司", "stamp_png": red, "angle": 12.5, "placement": {**source, "x": .7}},
                  {"company": "红色公司", "stamp_png": red, "angle": -12.5, "placement": source}]
        with ZipFile(BytesIO(stamp_docx_many(original, stamps))) as z:
            root = ET.fromstring(z.read(MAIN))
            anchors = root.xpath("//wp:anchor", namespaces=NS)
            embeds = [a.find(f".//{{{A}}}blip").get(f"{{{R}}}embed") for a in anchors]
            self.assertEqual(len(set(embeds)), 3)
            self.assertEqual(embeds[1], embeds[2])
            self.assertEqual([int(a.find(f".//{{{A}}}xfrm").get("rot")) for a in anchors],
                             [round(353.5 * 60000), 0, 0, 0])
        with self.assertRaisesRegex(ValueError, "至少"):
            stamp_docx_many(original, [])

    def test_centers_stamp_across_styled_runs_in_correct_signature_cell(self):
        company = "南京示例科技有限公司"
        other = "广州示例科技有限公司"
        table = f"""<w:tbl><w:tr><w:tc>{paragraph(other)}{paragraph('（盖章）')}</w:tc><w:tc>
            <w:p><w:r><w:t>公司：南京示例</w:t></w:r><w:r><w:rPr><w:b/></w:rPr>
            <w:t>科技有限公司</w:t></w:r></w:p>{paragraph('（盖  章）')}</w:tc></w:tr></w:tbl>"""
        original = package(paragraph(company) + table + paragraph("附件：" + company), {
            MAIN_RELS: f'<Relationships xmlns="{RELS}"><Relationship Id="rId1" Type="{R}/image" '
                       'Target="media/company-seal-1.png"/></Relationships>',
            "word/media/company-seal-1.png": b"existing drawing",
            "customXml/item1.xml": b"<test/>",
        })
        seal = stamp_image()
        output = stamp_docx(original, company, seal)
        with ZipFile(BytesIO(output)) as z:
            doc = ET.fromstring(z.read(MAIN))
            anchor, = doc.xpath("//wp:anchor", namespaces=NS)
            self.assertEqual(anchor.find("wp:extent", NS).get("cx"), "1440000")
            self.assertEqual(anchor.find("wp:extent", NS).get("cy"), "1368000")
            self.assertEqual(anchor.xpath("ancestor::w:r/w:rPr/w:b", namespaces=NS)[0].tag, f"{{{W}}}b")
            cell, = anchor.xpath("ancestor::w:tc", namespaces=NS)
            self.assertEqual("".join(cell.xpath("w:p[1]//w:t/text()", namespaces=NS)), "公司：" + company)
            self.assertEqual("".join(anchor.xpath("parent::w:drawing/preceding-sibling::w:t/text()", namespaces=NS)), "科")
            self.assertEqual(z.read("word/media/company-seal-1.png"), b"existing drawing")
            rel_id = anchor.find(f".//{{{A}}}blip").get(f"{{{R}}}embed")
            rels = ET.fromstring(z.read(MAIN_RELS))
            self.assertEqual(z.read("word/" + rels.find(f"{{{RELS}}}Relationship[@Id='{rel_id}']").get("Target")), seal)
            self.assertEqual(z.read("customXml/item1.xml"), b"<test/>")

    def test_selects_last_match_without_signature_hint(self):
        original = package(paragraph("正文：示例公司") + paragraph("落款：示例公司"))
        with ZipFile(BytesIO(stamp_docx(original, "示例公司", stamp_image(), angle=-3.5))) as z:
            doc = ET.fromstring(z.read(MAIN))
            position = doc.xpath("//wp:anchor/ancestor::w:p//w:t/text()", namespaces=NS)
            self.assertEqual("".join(position), "落款：示例公司")
            self.assertEqual(int(doc.find(f".//{{{A}}}xfrm").get("rot")), round(356.5 * 60000))

    def test_manual_anchor_in_spanning_paragraph_uses_absolute_page_coordinates(self):
        original = package(paragraph("第一页") + (
            '<w:p><w:r><w:t>前半</w:t><w:br w:type="page"/><w:t>后半</w:t></w:r></w:p>'
        ))
        placement = dict(paragraph=1, offset=4, widthMm=210, heightMm=297, x=0.60, y=0.75)
        result = stamp_docx(original, "文中没有的公司", stamp_image(), angle=12.5, placement=placement)
        with ZipFile(BytesIO(result)) as z:
            doc = ET.fromstring(z.read(MAIN))
            drawing, = doc.xpath("//w:drawing", namespaces=NS)
            self.assertEqual(drawing.getprevious().text, "后")
            self.assertEqual(drawing.getnext().text, "半")
            anchor = drawing.find("wp:anchor", NS)
            self.assertEqual(anchor.get("layoutInCell"), "0")
            for axis, dim, center in (("H", "cx", 4536000), ("V", "cy", 8019000)):
                pos = anchor.find(f"wp:position{axis}", NS)
                self.assertEqual(pos.get("relativeFrom"), "page")
                extent = int(anchor.find("wp:extent", NS).get(dim))
                self.assertAlmostEqual(int(pos.find("wp:posOffset", NS).text) + extent / 2, center, delta=1)
            self.assertEqual(anchor.find(f".//{{{A}}}xfrm").get("rot"), "0")
            with Image.open(BytesIO(z.read("word/media/company-seal-1.png"))) as rotated:
                self.assertEqual(rotated.mode, "RGBA")
                self.assertEqual(rotated.getpixel((0, 0))[3], 0)
                self.assertGreater(rotated.width, 100)
                self.assertEqual(int(anchor.find("wp:extent", NS).get("cx")), rotated.width * 14400)

    def test_manual_empty_paragraph_and_invalid_placement(self):
        original = package("<w:p/>")
        placement = dict(paragraph=0, offset=0, widthMm=210, heightMm=297, x=0.5, y=0.5)
        with ZipFile(BytesIO(stamp_docx(original, "公司", stamp_image(), angle=12.5, placement=placement))) as z:
            doc = ET.fromstring(z.read(MAIN))
            self.assertIsNotNone(doc.find(".//w:p/w:r/w:drawing", NS))
            self.assertEqual(doc.find(f".//{{{A}}}xfrm").get("rot"), "750000")
        for bad in ({"paragraph": None}, {"paragraph": -1}, {"offset": 1}, {"x": -0.1},
                    {"y": float("nan")}, {"heightMm": 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                stamp_docx(original, "公司", stamp_image(), placement={**placement, **bad})
        with self.assertRaisesRegex(ValueError, "旋转角度"):
            stamp_docx(original, "公司", stamp_image(), angle=float("inf"), placement=placement)

    def test_signature_field_requires_full_name_and_allows_stamp_hint(self):
        parent = "南京示例有限公司"
        branch = parent + "北京分公司"
        doc = package(paragraph("甲方：" + branch + "（盖章）"))
        with self.assertRaisesRegex(ValueError, "找不到"):
            stamp_docx(doc, parent, stamp_image())
        for suffix in ("（盖 章）", " （加盖公章）", " 签章处", "，乙方：其他公司", " 日期：2026年"):
            with self.subTest(suffix=suffix):
                original = package(paragraph("授权方：" + branch + suffix))
                with ZipFile(BytesIO(stamp_docx(original, branch, stamp_image()))) as z:
                    doc = ET.fromstring(z.read(MAIN))
                    self.assertEqual(len(doc.xpath("//wp:anchor", namespaces=NS)), 1)

    def test_reports_missing_company_deleted_text_and_invalid_files(self):
        company = "示例公司"
        for document in (package(paragraph("其他公司")),
                         package(paragraph("乙方：南京示例公司（盖章）")),
                         package(f"<w:p><w:del><w:r><w:t>{company}</w:t></w:r></w:del></w:p>")):
            with self.subTest(document=document), self.assertRaisesRegex(ValueError, "找不到"):
                stamp_docx(document, company, b"seal")
        with self.assertRaisesRegex(ValueError, "有效的 .docx"):
            stamp_docx(b"not a Word document", company, b"seal")
