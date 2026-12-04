"""Export a document with the stamps confirmed in the page preview."""

import base64
import hashlib
import json
from collections import OrderedDict
from functools import cache
from math import isfinite
from typing import NamedTuple
from urllib.parse import parse_qs


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_DOCX_BYTES = 32 << 20
MAX_STAMP_HEADER = 256 << 10
MAX_STAMPS = 100


class Stamp(NamedTuple):
    company: str
    angle: float
    position: tuple[int, float, float] | None
    style: str = "auto"
    uyghur: str = ""
    serial: str = ""
    font: str = "template"
    effect: str = "template"

    def render(self, renderer):
        return renderer(self.company, self.style, uyghur=self.uyghur, serial=self.serial,
                        font=self.font, effect=self.effect)


def query_fields(query):
    values = parse_qs(query, keep_blank_values=True, max_num_fields=15, errors="strict")
    if any(len(items) != 1 for items in values.values()):
        raise ValueError("盖章参数重复，请重新选择位置。")
    return {key: items[0] for key, items in values.items()}


def stamp_source_name(value):
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    if not name.strip() or not name.isprintable() or len(name) > 255:
        raise ValueError("文档名称须为 1 至 255 个可显示字符。")
    return name


def stamp_history_record(name, marks, fmt, content_type):
    extension = "zip" if content_type == "application/zip" else fmt
    stem = name[:-5] if name.lower().endswith(".docx") else name
    companies = dict.fromkeys(mark.company for mark in marks)
    return {"kind": "stamp", "name": name, "downloadName": f"{stem}-已盖章.{extension}",
            "mode": "自动定位" if marks[0].position is None else "手动定位",
            "company": "、".join(companies), "stampCount": len(marks), "format": fmt, "contentType": content_type}


def validate_company_name(name):
    if not isinstance(name, str) or not 2 <= len(name.strip()) <= 48 or not name.strip().isprintable():
        raise ValueError("请输入 2 至 48 个字符的公司全称。")
    return name.strip()


def stamp_parameters(fields, *, allow_position):
    from seal_fonts import validate_seal_font
    from seal_renderer import validate_seal_style, validate_text_effect

    allowed = {"company", "style", "uyghur", "serial", "font", "effect"}
    if allow_position:
        allowed.update(("angle", "page", "x", "y"))
    if not isinstance(fields, dict) or fields.keys() - allowed:
        raise ValueError("盖章参数无效，请重新选择位置。")
    name = validate_company_name(fields.get("company"))
    style = fields.get("style", "auto")
    uyghur = fields.get("uyghur", "")
    serial = fields.get("serial", "")
    validate_seal_style(style, uyghur, serial)
    font = fields.get("font", "template")
    effect = fields.get("effect", "template")
    validate_seal_font(font)
    validate_text_effect(effect)
    try:
        angle = float(fields.get("angle", "0"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("请输入有效的旋转角度。") from exc
    if isinstance(fields.get("angle"), bool) or not -180 <= angle <= 180:
        raise ValueError("旋转角度须在 -180 至 180 度之间。")
    if not {"page", "x", "y"}.intersection(fields):
        return Stamp(name, angle, None, style, uyghur, serial, font, effect)
    try:
        page, x, y = int(fields["page"]), float(fields["x"]), float(fields["y"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("请在页面预览中选择盖章位置。") from exc
    if (type(fields["page"]) not in (str, int) or page < 1
            or isinstance(fields["x"], bool) or isinstance(fields["y"], bool)
            or not (isfinite(x) and isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1)):
        raise ValueError("页码或坐标超出范围，请重新选择位置。")
    return Stamp(name, angle, (page, x, y), style, uyghur, serial, font, effect)


def read_stamp_list(stream, length):
    header = stream.readline(min(length, MAX_STAMP_HEADER + 1))
    if len(header) > MAX_STAMP_HEADER or not header.endswith(b"\n"):
        raise ValueError("印章位置清单过大或未接收完整。")
    try:
        payload = json.loads(header)
    except (ValueError, RecursionError) as exc:
        raise ValueError("无法读取印章位置清单。") from exc
    items = payload.get("stamps") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_STAMPS:
        raise ValueError(f"请放置 1 至 {MAX_STAMPS} 枚印章。")
    marks = [stamp_parameters(item, allow_position=True) for item in items]
    if any(mark.position is None for mark in marks):
        raise ValueError("每枚印章都需要在页面上选定位置。")
    return marks, length - len(header)


class StampPages:
    """Only page geometry and XML offsets survive a request, never uploaded files or page images.

    The server's processing queue serializes access to this cache.
    """

    def __init__(self):
        self._anchors = OrderedDict()

    def _render(self, key, document):
        from docx_pages import render_docx_pages

        pages = render_docx_pages(document)
        self._anchors[key] = [
            {field: page[field] for field in ("widthMm", "heightMm", "paragraph", "offset")}
            for page in pages
        ]
        self._anchors.move_to_end(key)
        if len(self._anchors) > 32:
            self._anchors.popitem(last=False)
        return pages

    def preview(self, owner, document):
        key = (owner, hashlib.sha256(document).digest())
        return {"pages": [
            {"widthMm": page["widthMm"], "heightMm": page["heightMm"],
             "canPlace": page["paragraph"] is not None,
             "image": "data:image/png;base64," + base64.b64encode(page["png"]).decode("ascii")}
            for page in self._render(key, document)
        ]}

    def placements(self, owner, document, positions):
        key = (owner, hashlib.sha256(document).digest())
        if key not in self._anchors:
            self._render(key, document)
        anchors = self._anchors[key]
        self._anchors.move_to_end(key)
        result = []
        for page, x, y in positions:
            if not 1 <= page <= len(anchors) or anchors[page - 1]["paragraph"] is None:
                raise ValueError(f"第 {page} 页没有可用的 Word 盖章位置，请在预览中重新选页。")
            result.append({**anchors[page - 1], "x": x, "y": y})
        return result

    def export(self, owner, document, marks, fmt, *, quality="high", max_kb=None, limit_scope="page"):
        from seal_renderer import render_seal
        from word_stamp import stamp_docx_many

        # Reuse identical faces within the export, regardless of their position or tilt.
        render = cache(render_seal)
        manual = marks[0].position is not None
        if fmt in ("pdf", "png", "jpg") and manual:
            from stamp_export import export_document

            overlays = []
            for mark in marks:
                page, x, y = mark.position
                overlays.append(dict(page=page, x=x, y=y, angle=mark.angle, png=mark.render(render)))
            return export_document(document, fmt, stamps=overlays, quality=quality, max_kb=max_kb, limit_scope=limit_scope)

        positions = self.placements(owner, document, [mark.position for mark in marks]) if manual else [None]
        records = [dict(company=mark.company, angle=mark.angle, stamp_png=mark.render(render), placement=place)
                   for mark, place in zip(marks, positions, strict=True)]
        stamped = stamp_docx_many(document, records)
        if fmt == "docx":
            from stamp_word_size import fit_word_file

            return fit_word_file(stamped, quality, max_kb), DOCX_MIME
        from stamp_export import export_document

        return export_document(stamped, fmt, quality=quality, max_kb=max_kb, limit_scope=limit_scope)
