"""Generate a local, editable Uyghur draft of a company name."""

import re

from pypinyin import lazy_pinyin


# Prefer established names and business terms to a phonetic spelling.
_TERMS = {
    "霍尔果斯市": "قورغاس شەھىرى", "霍尔果斯": "قورغاس",
    "乌鲁木齐市": "ئۈرۈمچى شەھىرى", "乌鲁木齐": "ئۈرۈمچى",
    "新疆维吾尔自治区": "شىنجاڭ ئۇيغۇر ئاپتونوم رايونى", "新疆": "شىنجاڭ",
    "伊犁": "ئىلى", "伊宁市": "غۇلجا شەھىرى", "伊宁": "غۇلجا",
    "喀什": "قەشقەر", "阿克苏": "ئاقسۇ", "和田": "خوتەن",
    "股份有限公司": "پاي چەكلىك شىركىتى", "有限责任公司": "چەكلىك مەسئۇلىيەت شىركىتى",
    "有限公司": "چەكلىك شىركىتى", "分公司": "شۆبە شىركىتى", "公司": "شىركىتى",
    "集团": "گۇرۇھى", "网络科技": "تور تېخنىكىسى", "信息技术": "ئۇچۇر تېخنىكىسى",
    "科技": "پەن-تېخنىكا", "技术": "تېخنىكا", "网络": "تور",
    "影视": "كىنو-تېلېۋىزىيە", "文化": "مەدەنىيەت", "传媒": "تاراتقۇ",
    "广告": "ئېلان", "服务": "مۇلازىمەت", "商贸": "سودا", "贸易": "سودا",
    "国际": "خەلقئارا", "旅游": "ساياھەت", "投资": "مەبلەغ سېلىش",
}
_TERM_PATTERN = re.compile("(" + "|".join(sorted(_TERMS, key=len, reverse=True)) + ")")
_HAN_RUN = re.compile(r"([〇㐀-䶿一-鿿豈-﫿\U00020000-\U000323af]+)")

# Common Mandarin loan-name spellings. Pinyin is processed per syllable so an
# ending -n followed by an initial g cannot turn into a single Uyghur ڭ.
_INITIALS = {
    "b": "ب", "p": "پ", "m": "م", "f": "ف", "d": "د", "t": "ت", "n": "ن",
    "l": "ل", "g": "گ", "k": "ك", "h": "خ", "j": "ج", "q": "چ", "x": "ش",
    "zh": "ج", "ch": "چ", "sh": "ش", "r": "ر", "z": "ز", "c": "س", "s": "س",
    "y": "ي", "w": "ۋ",
}
_FINALS = {
    "a": "ا", "ai": "ەي", "an": "ەن", "ang": "اڭ", "ao": "اۋ",
    "e": "ې", "ei": "ېي", "en": "ېن", "eng": "ېڭ", "er": "ېر",
    "i": "ى", "ia": "يا", "ian": "يەن", "iang": "ياڭ", "iao": "ياۋ",
    "ie": "يې", "in": "ىن", "ing": "ىڭ", "iong": "يۇڭ", "iu": "يۇ",
    "o": "و", "ong": "ۇڭ", "ou": "وۋ",
    "u": "ۇ", "ua": "ۇا", "uai": "ۇەي", "uan": "ۇەن", "uang": "ۇاڭ",
    "ui": "ۇي", "un": "ۈن", "uo": "و",
    "v": "ۈ", "van": "ۈەن", "ve": "ۆ", "vn": "ۈن",
}


def _spell(syllable):
    initial = syllable[:2] if syllable[:2] in ("zh", "ch", "sh") else syllable[:1]
    if initial not in _INITIALS:
        initial = ""
    final = syllable[len(initial):]
    # Mandarin omits the diaeresis in ju, qu, xu and yu, including their
    # compounds such as xuan. pypinyin uses 'v' for an explicit ü.
    if initial in ("j", "q", "x", "y") and final.startswith("u"):
        final = "v" + final[1:]
    if final not in _FINALS:
        return syllable
    return _INITIALS.get(initial, "ئ") + _FINALS[final]


def generate_uyghur_draft(company: str) -> str:
    """Translate known terms and transcribe other Han text, preserving mixed-script names."""
    words = []
    for part in _TERM_PATTERN.split(company.strip()):
        if part in _TERMS:
            words.append(_TERMS[part])
            continue
        for token in _HAN_RUN.split(part):
            if _HAN_RUN.fullmatch(token):
                # Keeping a run together lets the pinyin dictionary resolve polyphones.
                words.append("".join(_spell(syllable) for syllable in lazy_pinyin(token)))
            elif token.strip():
                words.append(token.strip())
    return " ".join(words)
