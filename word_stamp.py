"""Place a transparent company seal over an occurrence of its name in a Word document."""

from copy import copy
from io import BytesIO
from math import isfinite
import re
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from zlib import error as ZlibError

from lxml import etree as ET
from PIL import Image, UnidentifiedImageError


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
NS = {"w": W, "wp": WP}
MAIN = "word/document.xml"
MAIN_RELS = "word/_rels/document.xml.rels"
CONTENT_TYPES = "[Content_Types].xml"
_DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_SIGNATORY_LABEL = (
    r"(?:[甲乙丙丁]方|(?:被)?授权方|盖章单位|签章单位|公司(?:名称)?|单位名称|落款)"
    r"[ ]*(?:[（(][^（）()\n]{0,8}[）)])?[ ]*[:：]"
)
_SIGNATORY_FIELD = (
    rf"{_SIGNATORY_LABEL}[^\S\n]*(?P<field>[^\n；;。]*?)"
    rf"(?={_SIGNATORY_LABEL}|(?:签署日期|日期|法定代表人)\s*[:：]|[\n；;。]|$)"
)
_STAMP_SUFFIX = re.compile(
    r"[（(]?\s*(?:加\s*)?(?:盖\s*(?:公\s*)?章|公\s*章|签\s*章)"
    r"(?:\s*处)?\s*[）)]?"
)

# XPath excludes deleted text as well as paragraphs hidden inside a floating text box.
_PARAGRAPHS = ET.XPath(
    "w:body//w:p[not(ancestor::w:txbxContent or ancestor::w:del or ancestor::w:moveFrom)]",
    namespaces=NS,
)
_TEXT = ET.XPath(
    ".//w:r/*[self::w:t or self::w:br or self::w:cr or self::w:tab]"
    "[not(ancestor::w:txbxContent or ancestor::w:del or ancestor::w:moveFrom)]",
    namespaces=NS,
)


def _parse_xml(data):
    root = ET.fromstring(data, ET.XMLParser(resolve_entities=False, no_network=True))
    if root.getroottree().docinfo.doctype:
        raise ValueError("Word 文件包含不支持的 XML 文档类型。")
    return root


def _contains_stamp_hint(text):
    compact = "".join(text.split())
    return any(token in compact for token in ("盖章", "公章", "签章"))


def _find_position(paragraphs, company):
    # Track the original XML node/offset, since Word splits text at style changes.
    texts = []
    matches = []
    company_or_field = re.compile(_SIGNATORY_FIELD + "|" + re.escape(company))
    for index, paragraph in enumerate(paragraphs):
        parts = _TEXT(paragraph)
        segments = [(node.text or "") if node.tag == f"{{{W}}}t" else "\n" for node in parts]
        text = "".join(segments)
        texts.append(text)
        # Labelled fields identify the whole signatory. A parent company and
        # its branch can have the same prefix but use different seals.
        start = -1
        if company in text:
            for occurrence in company_or_field.finditer(text):
                field = occurrence.group("field")
                if field is None:
                    start = occurrence.start()
                elif field.startswith(company):
                    remainder = field[len(company):].strip().strip("，,").strip()
                    if not remainder or _STAMP_SUFFIX.fullmatch(remainder):
                        start = occurrence.start("field")
        if start < 0:
            continue
        middle = start + len(company) // 2
        for node, segment in zip(parts, segments):
            if middle < len(segment):
                matches.append((index, node, middle))
                break
            middle -= len(segment)

    if not matches:
        raise ValueError("在 Word 正文或表格中找不到公司全称，可手动选择盖章位置。")

    def rank(match):
        index = match[0]
        parent = paragraphs[index].getparent()
        if _contains_stamp_hint(texts[index]):
            return 2, index
        # A marker beside another table cell belongs to that cell's signatory.
        for neighbor in (index + 1, index - 1):
            if (0 <= neighbor < len(texts)
                    and paragraphs[neighbor].getparent() is parent
                    and _contains_stamp_hint(texts[neighbor])):
                return 1, index
        return 0, index

    _, node, offset = max(matches, key=rank)
    return node, offset


def _next_name(used, pattern):
    number = 1
    while pattern.format(number) in used:
        number += 1
    return pattern.format(number)


def _drawing(company, image_rel, drawing_id, width, height, angle, position, z_order):
    if position is None:
        horizontal, vertical = "character", "line"
        left, top = -width // 2, -height * 3 // 5
    else:
        horizontal = vertical = "page"
        cx, cy = position
        left, top = round(cx - width / 2), round(cy - height / 2)
    drawing = ET.fromstring(f"""
        <w:drawing xmlns:w="{W}" xmlns:wp="{WP}" xmlns:a="{A}" xmlns:pic="{PIC}" xmlns:r="{R}">
          <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0"
              relativeHeight="{z_order}" behindDoc="0" locked="0" layoutInCell="{int(position is None)}" allowOverlap="1">
            <wp:simplePos x="0" y="0"/>
            <wp:positionH relativeFrom="{horizontal}"><wp:posOffset>{left}</wp:posOffset></wp:positionH>
            <wp:positionV relativeFrom="{vertical}"><wp:posOffset>{top}</wp:posOffset></wp:positionV>
            <wp:extent cx="{width}" cy="{height}"/>
            <wp:wrapNone/>
            <wp:docPr id="{drawing_id}" name="Company Seal"/>
            <wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>
            <a:graphic><a:graphicData uri="{PIC}"><pic:pic>
              <pic:nvPicPr><pic:cNvPr id="{drawing_id}" name="stamp.png"/><pic:cNvPicPr/></pic:nvPicPr>
              <pic:blipFill><a:blip r:embed="{image_rel}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
              <pic:spPr><a:xfrm rot="{round((angle % 360) * 60000)}"><a:off x="0" y="0"/><a:ext cx="{width}" cy="{height}"/></a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
            </pic:pic></a:graphicData></a:graphic>
          </wp:anchor>
        </w:drawing>
    """)
    drawing.find(".//wp:docPr", NS).set("descr", company + "公章")
    return drawing


def _insert_drawings(node, offset, drawings):
    if node.tag == f"{{{W}}}p":
        ET.SubElement(node, f"{{{W}}}r").extend(drawings)
        return
    if offset:
        suffix = copy(node)
        node.text, suffix.text = node.text[:offset], node.text[offset:]
        for part in (node, suffix):
            if part.text != part.text.strip():
                part.set(XML_SPACE, "preserve")
        node.addnext(suffix)
        node = suffix
    for drawing in drawings:
        node.addprevious(drawing)


def _manual_position(paragraphs, placement, anchor_cache):
    paragraph_index = placement.get("paragraph")
    offset = placement.get("offset")
    if (type(paragraph_index) is not int or not 0 <= paragraph_index < len(paragraphs)
            or type(offset) is not int or offset < 0):
        raise ValueError("此页无法定位盖章锚点，请重新预览或选择其他页。")
    paragraph = paragraphs[paragraph_index]
    width, height = placement.get("widthMm"), placement.get("heightMm")
    x, y = placement.get("x"), placement.get("y")
    if (not all(type(v) in (float, int) and isfinite(v) for v in (width, height, x, y))
            or min(width, height) <= 0 or not (0 <= x <= 1 and 0 <= y <= 1)):
        raise ValueError("盖章坐标无效，请在预览页面上重新选择位置。")
    center = (x * width * 36000, y * height * 36000)
    key = (paragraph_index, offset)
    if key in anchor_cache:
        node, node_offset = anchor_cache[key]
        return node, node_offset, center
    for node in _TEXT(paragraph):
        length = len(node.text or "") if node.tag == f"{{{W}}}t" else 1
        if offset < length:
            anchor_cache[key] = node, offset
            return node, offset, center
        offset -= length
    if offset == 0:
        anchor_cache[key] = paragraph, 0
        return paragraph, 0, center
    raise ValueError("盖章位置与文档不一致，请重新预览文档。")


def _prepare_image(stamp_png, baked_angle):
    try:
        with Image.open(BytesIO(stamp_png), formats=["PNG"]) as seal:
            if not baked_angle:
                return stamp_png, seal.width, seal.height, seal.width
            # LibreOffice can omit a rotated floating shape when the anchor
            # falls on a continuation page. Rotate its transparent pixels and
            # retain the base width as the scale for the expanded canvas.
            rotated = seal.convert("RGBA").rotate(
                -baked_angle, resample=Image.Resampling.BICUBIC, expand=True)
            buffer = BytesIO()
            rotated.save(buffer, "PNG")
            return buffer.getvalue(), rotated.width, rotated.height, seal.width
    except UnidentifiedImageError as exc:
        raise ValueError("无法读取印章图片，请检查印章模板。") from exc


def _edit_package(source, stamps):
    infos = source.infolist()
    names = set(source.namelist())
    if len(infos) > 4096 or sum(i.file_size for i in infos) > 128 * 1024 * 1024:
        raise ValueError("Word 文件解压后过大，请缩小图片或拆分文档。")
    if len(names) != len(infos) or any(i.flag_bits & 1 for i in infos):
        raise ValueError("请上传未加密的标准 .docx 文件。")

    types = _parse_xml(source.read(CONTENT_TYPES))
    main_type = types.find(f"{{{TYPES}}}Override[@PartName='/{MAIN}']")
    if main_type is None or main_type.get("ContentType") != _DOCX_TYPE:
        raise ValueError("请将文件另存为 Word 文档（.docx）后上传。")
    document = _parse_xml(source.read(MAIN))
    if document.find("w:body", NS) is None:
        raise ValueError("当前 Word 格式无法识别，请另存为标准 .docx 后上传。")
    rels = (_parse_xml(source.read(MAIN_RELS)) if MAIN_RELS in names
            else ET.Element(f"{{{RELS}}}Relationships", nsmap={None: RELS}))
    has_png_type = any(t.get("Extension", "").lower() == "png" and t.get("ContentType") == "image/png"
                       for t in types)
    rel_ids = {rel.get("Id") for rel in rels}
    drawing_ids = set(document.xpath("//wp:docPr/@id", namespaces=NS))
    paragraphs = _PARAGRAPHS(document)
    page_anchors, signatories = {}, {}
    images, media, insertions = {}, {}, {}
    for order, stamp in enumerate(stamps):
        company, stamp_png, size, angle, placement = stamp
        if placement is None:
            if company not in signatories:
                signatories[company] = _find_position(paragraphs, company)
            node, offset = signatories[company]
            center = None
        else:
            node, offset, center = _manual_position(paragraphs, placement, page_anchors)
        baked_angle = angle if placement is not None and placement["offset"] > 0 else 0
        image_key = (stamp_png, baked_angle)
        if image_key not in images:
            png, width, height, base_width = _prepare_image(stamp_png, baked_angle)
            media_path = _next_name(names, "word/media/company-seal-{}.png")
            names.add(media_path)
            media[media_path] = png
            image_rel = _next_name(rel_ids, "rId{}")
            rel_ids.add(image_rel)
            ET.SubElement(rels, f"{{{RELS}}}Relationship", Id=image_rel, Type=f"{R}/image",
                          Target=media_path.removeprefix("word/"))
            if not has_png_type:
                ET.SubElement(types, f"{{{TYPES}}}Override", PartName="/" + media_path, ContentType="image/png")
            images[image_key] = image_rel, width, height, base_width
        image_rel, width, height, base_width = images[image_key]
        drawing_id = _next_name(drawing_ids, "{}")
        drawing_ids.add(drawing_id)
        # WPS rounds nearby relativeHeight values into the same drawing layer.
        # Use the spacing written by Word so later stamps stay in front even
        # when their source text anchor occurs earlier in the document.
        z_order = 251658240 + order * 1024
        drawing = _drawing(company, image_rel, drawing_id, round(size * width / base_width),
                           round(size * height / base_width), angle - baked_angle, center, z_order)
        insertions.setdefault(node, {}).setdefault(offset, []).append(drawing)

    # Resolve every anchor against the untouched text, then split each text
    # node from right to left. An earlier split cannot shift a later stamp.
    for node, positions in insertions.items():
        for offset in sorted(positions, reverse=True):
            _insert_drawings(node, offset, positions[offset])

    updated = {MAIN: document, MAIN_RELS: rels, CONTENT_TYPES: types}
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as target:
        for info in infos:
            if info.filename not in updated:
                target.writestr(info, source.read(info))
        for path, xml in updated.items():
            target.writestr(path, ET.tostring(xml, encoding="UTF-8", xml_declaration=True, standalone=True))
        for path, png in media.items():
            target.writestr(path, png)
    return output.getvalue()


def _validated_stamp(stamp):
    if not isinstance(stamp, dict) or not isinstance(stamp.get("company"), str):
        raise ValueError("请输入完整的公司名称。")
    company = stamp["company"].strip()
    if not company or "\n" in company or "\r" in company:
        raise ValueError("请输入完整的公司名称。")
    stamp_png = stamp.get("stamp_png")
    if not isinstance(stamp_png, bytes) or not stamp_png:
        raise ValueError("无法读取印章图片，请检查印章模板。")
    diameter_mm = stamp.get("diameter_mm", 40)
    if type(diameter_mm) not in (int, float) or not isfinite(diameter_mm) or not 10 <= diameter_mm <= 80:
        raise ValueError("印章直径应在 10 至 80 毫米之间。")
    angle = stamp.get("angle", 0)
    if type(angle) not in (int, float) or not isfinite(angle) or not -180 <= angle <= 180:
        raise ValueError("旋转角度应在 -180 至 180 度之间。")
    placement = stamp.get("placement")
    if placement is not None and not isinstance(placement, dict):
        raise ValueError("盖章位置无效，请重新选择。")
    return company, stamp_png, round(diameter_mm * 36000), angle, placement


def stamp_docx_many(document: bytes, stamps: list[dict]) -> bytes:
    """Insert stamps from back to front in a single edit of the original DOCX."""
    if not isinstance(stamps, list) or not stamps:
        raise ValueError("请至少放置一枚印章。")
    if len(document) > 32 * 1024 * 1024:
        raise ValueError("Word 文件超过 32 MB，请缩小文件后重试。")
    try:
        with ZipFile(BytesIO(document)) as source:
            return _edit_package(source, [_validated_stamp(stamp) for stamp in stamps])
    except (BadZipFile, KeyError, ET.XMLSyntaxError, NotImplementedError, EOFError, ZlibError) as exc:
        raise ValueError("无法读取 Word 文件，请上传有效的 .docx 文档。") from exc


def stamp_docx(document: bytes, company: str, stamp_png: bytes, diameter_mm: float = 40,
               *, angle: float = 0, placement: dict | None = None) -> bytes:
    """Stamp a signatory or a preview page. Positive angles rotate clockwise."""
    return stamp_docx_many(document, [{"company": company, "stamp_png": stamp_png, "diameter_mm": diameter_mm,
                                       "angle": angle, "placement": placement}])
