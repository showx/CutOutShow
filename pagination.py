"""Page numbers used by the workbench and admin directory endpoints."""

import re
from urllib.parse import parse_qsl


PAGE_SIZE = 20


def parse_page(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", value):
        raise ValueError("页码须为正整数。")
    return int(value)


def requested_page(query):
    if not query:
        return 1
    fields = parse_qsl(query, keep_blank_values=True, max_num_fields=2)
    if len(fields) != 1 or fields[0][0] != "page":
        raise ValueError("请提供一个有效的页码。")
    return parse_page(fields[0][1])


def clamp_page(page, total):
    return max(1, min(page, (total + PAGE_SIZE - 1) // PAGE_SIZE))
