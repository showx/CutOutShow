"""Quality settings shared by the document and image download formats."""

import re


MAX_EXPORT_KB = 96 * 1024


def validate_quality(quality, max_kb):
    if not isinstance(quality, str) or quality not in ("high", "standard", "compact"):
        raise ValueError("请选择清晰、标准或小文件。")
    if max_kb is not None and (type(max_kb) is not int or not 1 <= max_kb <= MAX_EXPORT_KB):
        raise ValueError(f"大小上限须为 1 至 {MAX_EXPORT_KB} 之间的整数 KB。")


def export_options(fields, fmt):
    quality = fields.pop("quality", "high")
    value = fields.pop("max_kb", "")
    if not isinstance(value, str) or (value and not re.fullmatch("[0-9]{1,8}", value)):
        raise ValueError("大小上限请填写整数 KB，或留空。")
    max_kb = int(value) if value else None
    validate_quality(quality, max_kb)
    image = fmt in ("jpg", "png")
    scope = fields.pop("limit_scope", "page" if image else "file")
    if scope not in ("page", "file") or (scope == "page" and not image):
        raise ValueError("请选择适用于当前导出格式的大小限制范围。")
    return {"quality": quality, "max_kb": max_kb, "limit_scope": scope}
