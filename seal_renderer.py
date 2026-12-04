"""Render transparent company seals from a layered, locally supplied PSD."""

import argparse
from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
from html import escape
import io
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Lock
import unicodedata

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from preview_runtime import external_environment, runtime_directory
from seal_fonts import chinese_font, find_source_font, validate_seal_font


DEFAULT_PSD = runtime_directory() / "data" / "seals.psd"
GENERIC_LAYER = "可编辑。泛用。"
HORGOS_LAYER = "可编辑。霍尔果斯其他类型的公司用这个修改文字"
_PREPARE_LOCK = Lock()


def _template():
    path = Path(os.environ.get("STAMP_PSD_PATH") or DEFAULT_PSD).resolve()
    try:
        stat = path.stat()
    except OSError as exc:
        raise ValueError("未找到印章模板，请配置 data/seals.psd 或 STAMP_PSD_PATH。") from exc
    return path, stat.st_size, stat.st_mtime_ns


def _open_psd(path):
    from psd_tools import PSDImage

    try:
        return PSDImage.open(path)
    except Exception as exc:
        raise ValueError("无法读取印章 PSD，请检查模板文件。") from exc


@dataclass(frozen=True)
class Layout:
    count: int
    span: float       # arc covered by the example, in radians
    radius: float     # pixels in the unscaled ring/star smart object
    font_size: float  # same coordinate system as radius
    width_scale: float
    center: float = 0
    ink_height: float = 0
    font_name: str = ""
    tracking: float = 0
    faux_bold: bool = False
    offset: tuple[float, float] = (0, 0)


@dataclass(frozen=True)
class Template:
    digest: str
    general: bytes
    layouts: tuple[Layout, ...]
    horgos: bytes | None


def _embedded(layer):
    if layer is None or layer.kind != "smartobject" or layer.smart_object.kind != "data":
        raise ValueError("印章 PSD 需要嵌入可编辑的章底和文字智能对象。")
    return layer.smart_object.data


def _measure_layout(layer, count, text_size, placement_scale, *, regional=False, bottom=False):
    # Only measure the sample's alpha channel. None of its text pixels are
    # passed to the output. Measuring the raster captures Photoshop's tracking
    # and curved text path, including the invisible alternative lengths.
    raster = layer.topil()
    if raster is None or "A" not in raster.getbands():
        raise ValueError("PSD 字数样例缺少可读取的文字图层像素。")
    y, x = np.nonzero(np.asarray(raster.getchannel("A")) >= 64)
    if not len(x):
        raise ValueError("PSD 字数样例的文字图层为空。")
    x = x + layer.left - text_size[0] / 2
    y = text_size[1] / 2 - y - layer.top
    angles = np.arctan2(x, y)
    if bottom:
        angles %= 2 * math.pi
    first, last = np.percentile(angles, [0.25, 99.75])
    inner, radius, outer = np.percentile(np.hypot(x, y), [2, 50, 98]) * placement_scale
    style = layer.engine_dict["StyleRun"]["RunArray"][0]["StyleSheet"]["StyleSheetData"]
    font_size = float(style["FontSize"]) * math.hypot(*layer.transform[:2]) * placement_scale
    font_name = ""
    if "Font" in style:
        font_name = layer.resource_dict["FontSet"][int(style["Font"])]["Name"].value
    bold = style.get("FauxBold", False)
    return Layout(count, float(last - first), float(radius), font_size, float(style.get("HorizontalScale", 1)),
                  float((last + first) / 2) if regional else 0, float(outer - inner),
                  font_name, float(style.get("Tracking", 0)), bool(getattr(bold, "value", bold)))


@lru_cache(maxsize=2)
def _read_template(template):
    path = template[0]
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        psd = _open_psd(source)
    generic = next((layer for layer in psd if layer.name == GENERIC_LAYER), None)
    base_data = _embedded(generic)
    base = _open_psd(io.BytesIO(base_data))
    text = next((layer for layer in base.descendants() if layer.name == "字" and layer.kind == "smartobject"), None)
    text_document = _open_psd(io.BytesIO(_embedded(text)))
    from seal_text_effects import face_center

    x1, y1, x2, y2, x3, y3, x4, y4 = text.smart_object.transform_box
    cx, cy = face_center(base, "环")
    offset = ((x1 + x2 + x3 + x4) / 4 - cx, (y1 + y2 + y3 + y4) / 4 - cy)
    rotation = math.atan2(y2 - y1, x2 - x1)
    placement_scale = math.hypot(x2 - x1, y2 - y1) / text_document.width
    layouts = []
    for layer in text_document.descendants():
        match = re.fullmatch(r"([1-9]\d*)个字", layer.name)
        if layer.kind == "type" and match:
            layout = _measure_layout(layer, int(match[1]), text_document.size, placement_scale, regional=True)
            layouts.append(replace(layout, center=layout.center + rotation, offset=offset))
    if not layouts:
        raise ValueError("印章 PSD 中未找到按字数命名的弧形文字样例。")
    horgos = next((layer for layer in psd if layer.name == HORGOS_LAYER and layer.kind == "smartobject"
                   and layer.smart_object.kind == "data"), None)
    return Template(digest, base_data, tuple(sorted(layouts, key=lambda layout: layout.count)),
                    _embedded(horgos) if horgos is not None else None)


@lru_cache(maxsize=2)
def _regional_layouts(base_data):
    from seal_text_effects import face_center

    base = _open_psd(io.BytesIO(base_data))
    cx, cy = face_center(base, "图层 3")
    offset = (base.width / 2 - cx, base.height / 2 - cy)
    groups = {"zh": [], "ug": [], "serial": []}
    for layer in base.descendants():
        if layer.kind != "type":
            continue
        text = layer.text.strip()
        if re.fullmatch("[0-9]+", text):
            key = "serial"
        elif any(unicodedata.bidirectional(c) == "AL" for c in text):
            key = "ug"
        elif re.search(r"[\u3400-\u9fff]", text):
            key = "zh"
        else:
            continue
        arc = _measure_layout(layer, len(text), base.size, 1, regional=True, bottom=key == "serial")
        groups[key].append(replace(arc, offset=offset))
    if [len(groups[key]) for key in ("zh", "ug", "serial")] != [2, 2, 1]:
        raise ValueError("霍尔果斯模板需要中文、维文各内外两条文字弧以及底部编号图层。")
    return {key: sorted(arcs, key=lambda arc: arc.radius, reverse=True) for key, arcs in groups.items()}


def list_seal_styles():
    from seal_alternate import alternate_available

    template = _read_template(_template())
    styles = [{"id": "auto", "label": "通用圆章"}]
    if template.horgos:
        styles.append({"id": "horgos", "label": "霍尔果斯双语圆章"})
    if alternate_available():
        styles.append({"id": "alternate", "label": "斑驳圆章"})
    return styles


_EFFECTS = {"template": "随模板", "overprint": "通用叠印", "grain": "双语章颗粒", "distressed": "斑驳贴印"}


def list_text_effects():
    from seal_alternate import alternate_available

    template = _read_template(_template())
    available = ["template", "overprint"]
    if template.horgos:
        available.append("grain")
    if alternate_available():
        available.append("distressed")
    return [{"id": key, "label": _EFFECTS[key]} for key in available]


def validate_text_effect(effect):
    if not isinstance(effect, str) or effect not in _EFFECTS:
        raise ValueError("请选择可用的文字墨效。")


def text_ink(effect, style):
    from seal_text_effects import overprint_ink, grain_ink

    validate_text_effect(effect)
    if effect == "template":
        effect = {"auto": "overprint", "horgos": "grain", "alternate": "distressed"}[style]
    if effect == "distressed":
        from seal_alternate import distressed_ink

        return distressed_ink()
    template = _read_template(_template())
    if effect == "grain":
        if not template.horgos:
            raise ValueError("当前 PSD 未提供双语章颗粒墨效。")
        return grain_ink(template.horgos)
    return overprint_ink(template.general)


def validate_seal_style(style, uyghur="", serial=""):
    if not isinstance(style, str) or style not in ("auto", "horgos", "alternate"):
        raise ValueError("请选择可用的印章样式。")
    if not isinstance(uyghur, str) or not isinstance(serial, str):
        raise ValueError("维文全称和印章编号须为文本。")
    if style != "horgos" and uyghur:
        raise ValueError("维文全称仅适用于霍尔果斯双语圆章。")
    if style == "auto" and serial:
        raise ValueError("通用圆章样式不支持印章编号。")
    if len(uyghur) > 96 or any(not c.isprintable() and c not in "\u200c\u200d\u00a0" for c in uyghur):
        raise ValueError("维文全称最多 96 个字符，请使用单行文本。")
    if serial and not re.fullmatch(r"[0-9]{1,18}", serial):
        raise ValueError("印章编号须为 1 至 18 位半角数字。")


def _gimp():
    candidates = [os.environ.get("GIMP_EXECUTABLE"), "gimp-console-3.2", "gimp-console-3.0",
                  "gimp-console", "gimp-3.2", "gimp-3.0", "gimp"]
    if os.name == "nt":
        program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        user_programs = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Programs"
        for root in [program_files, user_programs]:
            candidates.extend(str(path) for path in root.glob("GIMP 3*/bin/gimp-console-3*.exe"))
            candidates.extend(str(path) for path in root.glob("GIMP 3*/bin/gimp-3*.exe"))
    for candidate in candidates:
        if candidate and (resolved := shutil.which(candidate)):
            return resolved
    raise RuntimeError("印章尚未导入，请安装 GIMP 3，或在容器中运行 python seal_renderer.py --prepare。")


def _ink(image):
    rgba = np.asarray(image.convert("RGBA"), dtype=np.float32) / 255
    rgb = rgba[:, :, :3]
    # Solve the source-over-white equation so pale ink keeps its original
    # appearance while the scanned white paper lets document text through.
    density = 1 - rgb.min(axis=2)
    chroma = rgb[:, :, 0] - np.minimum(rgb[:, :, 1], rgb[:, :, 2])
    alpha = np.where(chroma > 0.025, density * rgba[:, :, 3], 0)
    pigment = 1 - (1 - rgb) / np.maximum(density[:, :, None], 1e-6)
    output = np.dstack((pigment, alpha))
    rgba8 = np.clip(np.rint(output * 255), 0, 255).astype("uint8")
    rgba8[rgba8[:, :, 3] == 0] = 0
    result = Image.fromarray(rgba8)
    bounds = Image.fromarray(alpha > 0.08).getbbox()
    if not bounds:
        raise ValueError("模板图层中没有可识别的红色印迹。")
    return result.crop(bounds)


def _prepare(digest, base_data, style="auto"):
    # Retain compatibility with the clean, GIMP-exported base from previously
    # prepared installations. The eight named example PNGs are never read.
    layer = {"auto": GENERIC_LAYER, "horgos": HORGOS_LAYER, "alternate": "alternate-ring-star-v3"}[style]
    key = hashlib.sha256(layer.encode("utf-8")).hexdigest()
    cache_dir = DEFAULT_PSD.parent / "seal-cache" / ("v1-" + digest)
    dest = cache_dir / (key + ".png")
    with _PREPARE_LOCK:
        if dest.is_file():
            return dest
        binary = _gimp()
        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache_dir, prefix="import-") as work:
            folder = Path(work)
            (folder / "base.psb").write_bytes(base_data)
            script = Path(__file__).resolve().with_name("seal_gimp_batch.py")
            env = external_environment(CUTOUT_SEAL_JOB=work, CUTOUT_SEAL_SCRIPT=str(script))
            env["CUTOUT_SEAL_STYLE"] = style
            # GIMP's plug-ins need its own Python/GI installation, even if the
            # web service is running in an activated Python virtual environment.
            env["PATH"] = str(Path(binary).resolve().parent) + os.pathsep + env.get("PATH", "")
            # Only fixed code is passed to the interpreter. All filenames and
            # layer names reach the batch through the environment.
            command = "import os, runpy; runpy.run_path(os.environ['CUTOUT_SEAL_SCRIPT'])"
            args = [binary, "-nidf", "--batch-interpreter=python-fu-eval", "-b", command, "--quit"]
            try:
                process = subprocess.run(args, env=env, capture_output=True, timeout=120,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("GIMP 导入印章模板超时，请稍后重试。") from exc
            if process.returncode or not (folder / "complete").is_file():
                logging.error("GIMP seal import failed: %s", process.stderr[-3000:].decode("utf-8", "replace"))
                raise RuntimeError("GIMP 未能导入印章图层，请检查模板和 GIMP 3 的 Python 批处理组件。")
            raw = folder / "base.png"
            with Image.open(raw) as image:
                if style == "alternate":
                    from seal_alternate import clean_face

                    ink = clean_face(image)
                else:
                    ink = _ink(image)
            ink.save(raw)
            raw.replace(dest)
    return dest


def _canvas(base):
    width = 800
    height = round(base.height * width / base.width)
    if not 0.8 * width <= height <= 1.2 * width:
        raise ValueError("印章章底比例异常，请检查 PSD 内的圆环和五星。")
    seal = base.resize((width, height), Image.Resampling.LANCZOS)
    return seal, width / base.width


def _multiply_passes(ink, first, second, opacity):
    # The texture encodes the final, fully covered two-pass color on white.
    # Recover its single-pass color so independent blurred edges can be
    # composited with the PSD's actual Multiply opacity.
    rgba = np.asarray(ink, dtype=np.float32) / 255
    final = 1 - (1 - rgba[:, :, :3]) * rgba[:, :, 3:]
    root = np.sqrt((1 - opacity) ** 2 + 4 * opacity * final)
    single = (2 * final) / np.maximum((1 - opacity) + root, 1e-6)
    absorption = 1 - single
    first = np.asarray(first, dtype=np.float32)[:, :, None] / 255
    second = np.asarray(second, dtype=np.float32)[:, :, None] * (opacity / 255)
    rgb = (1 - first * absorption) * (1 - second * absorption)
    alpha = 1 - rgb.min(axis=2, keepdims=True)
    pigment = 1 - (1 - rgb) / np.maximum(alpha, 1e-6)
    pixels = np.clip(np.rint(np.concatenate((pigment, alpha), axis=2) * 255), 0, 255).astype(np.uint8)
    pixels[pixels[:, :, 3] == 0] = 0
    return Image.fromarray(pixels)


def _imprint(seal, mask, texture, xy):
    x, y = xy
    passes = texture.info.get("print_passes")
    if passes:
        radii, mode, opacity = passes
        native = texture.info["native_pixel"]
        padding = math.ceil(3 * max(radii) + 2 * native)
        mask = ImageOps.expand(mask, border=padding)
        x, y = x - padding, y - padding
        if native > 1:
            low = (max(1, round(mask.width / native)), max(1, round(mask.height / native)))
            mask = mask.resize(low, Image.Resampling.BOX).resize(mask.size, Image.Resampling.BICUBIC)
    ink = texture.crop((x, y, x + mask.width, y + mask.height))
    if passes:
        first, second = (mask.filter(ImageFilter.GaussianBlur(radius)) for radius in radii)
        if mode == b"mul ":
            seal.alpha_composite(_multiply_passes(ink, first, second, opacity), (x, y))
            return
        mask = ImageChops.screen(first, second.point(lambda a: round(opacity * a)))
    ink.putalpha(ImageChops.multiply(ink.getchannel("A"), mask))
    seal.alpha_composite(ink, (x, y))


def _draw_characters(seal, scale, texture, name, layout, *, font="template"):
    width, height = seal.size
    if texture.size != seal.size:
        texture = texture.resize(seal.size, Image.Resampling.BILINEAR)
    count = len(name)
    # Short names retain the nearest sample's character spacing. For longer
    # names retain its arc and reduce glyph size before fitting their width.
    font_scale = min(1.0, math.sqrt(layout.count / count))
    font_size = layout.font_size * scale * font_scale
    radius = (layout.radius + layout.font_size * (1 - font_scale) / 2) * scale
    span = layout.span * min(1, count / layout.count)
    step = span / count
    face = font
    font = chinese_font(max(1, round(font_size)), face, layout.font_name)
    # At 800 px SimSun fallback measures slightly lighter on all three
    # reference faces. A fractional coverage correction matches their native
    # sample strokes while keeping original or explicitly selected fonts intact.
    compensate = (face == "template" and layout.font_name == "SongTi_GB2312"
                  and font.getname()[0].casefold() == "simsun")
    stroke = round(font_size / 50) if layout.faux_bold else 0
    max_width = max(1, round(2 * radius * math.sin(step / 2) * 0.94))
    missing = bytes(font.getmask("\U0010ffff"))
    for index, char in enumerate(name):
        if char.isspace():
            continue
        if bytes(font.getmask(char)) == missing:
            raise ValueError(f"当前印章字体缺少字符「{char}」，请配置含该字符的中文字体。")
        left, top, right, bottom = font.getbbox(char, stroke_width=stroke)
        glyph = Image.new("L", (max(1, right - left), max(1, bottom - top)))
        ImageDraw.Draw(glyph).text((-left, -top), char, fill=255, font=font, stroke_width=stroke)
        glyph_width = max(1, min(max_width, round(glyph.width * layout.width_scale)))
        glyph = glyph.resize((glyph_width, glyph.height), Image.Resampling.LANCZOS)
        angle = layout.center - span / 2 + (index + 0.5) * step
        mask = glyph.rotate(-math.degrees(angle), Image.Resampling.BICUBIC, expand=True)
        if compensate:
            mask = Image.blend(mask, mask.filter(ImageFilter.MaxFilter(3)), .22 * font_scale)
        x = (width - mask.width) / 2 + radius * math.sin(angle) + layout.offset[0] * scale
        y = (height - mask.height) / 2 - radius * math.cos(angle) + layout.offset[1] * scale
        xy = (round(x), round(y))
        _imprint(seal, mask, texture, xy)


def _typeset(base, name, layouts, texture, font="template"):
    seal, scale = _canvas(base)
    layout = min(layouts, key=lambda sample: abs(sample.count - len(name)))
    _draw_characters(seal, scale, texture, name, layout, font=font)
    return seal


def _split_suffix(name, endings, *, word_boundary=False):
    for suffix in endings:
        prefix = name[:-len(suffix)]
        if name.endswith(suffix) and prefix.strip() and (not word_boundary or prefix[-1].isspace()):
            return prefix.strip(), suffix
    return name, ""


@lru_cache(maxsize=2)
def _rtl_font(font_name):
    import pymupdf

    found = find_source_font(font_name or "UKIJNasq")
    if found:
        path, index = found
        if path.suffix.lower() not in (".ttc", ".otc"):
            return path.read_bytes()
        from fontTools.ttLib import TTFont

        with TTFont(path, fontNumber=index) as face:
            buffer = io.BytesIO()
            face.save(buffer)
            return buffer.getvalue()
    return pymupdf.Font(script=pymupdf.UCDN_SCRIPT_ARABIC, language="ug").buffer


def _rtl_mask(text, layout=None):
    # Shape the entire line before bending, including contextual Uyghur forms.
    import pymupdf

    archive = pymupdf.Archive()
    archive.add((_rtl_font(layout.font_name if layout else "UKIJNasq"), "naskh.ttf"))
    css = ("@font-face {font-family: ug; src: url(naskh.ttf);} "
           "* {font-family: ug; font-size: 64pt; margin: 0; padding: 0;}")
    with pymupdf.open() as document:
        page = document.new_page(width=max(240, len(text) * 100 + 128), height=180)
        page.insert_htmlbox(page.rect, '<div dir="rtl" lang="ug">' + escape(text) + '</div>',
                            css=css, archive=archive)
        pix = page.get_pixmap(alpha=True)
        mask = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples).getchannel("A")
    bounds = mask.getbbox()
    if not bounds:
        raise ValueError("无法绘制维文全称，请核对文字。")
    return mask.crop(bounds)


@lru_cache(maxsize=4)
def _serial_font(source):
    bold = "bold" in source.casefold()
    candidates = ([source, "Arial-BoldMT", "LiberationSans-Bold", "DejaVuSans-Bold", "NotoSansCJKsc-Bold"]
                  if bold else [source, "ArialMT", "LiberationSans", "DejaVuSans", "NotoSansCJKsc-Regular"])
    for name in candidates:
        if found := find_source_font(name):
            return ImageFont.truetype(str(found[0]), size=100, index=found[1])
    # MuPDF's bundled Helvetica derivatives also provide the required weight.
    import pymupdf

    font = pymupdf.Font("hebo" if bold else "helv")
    return ImageFont.truetype(io.BytesIO(font.buffer), size=100)


def _serial_mask(text, layout=None):
    font = _serial_font(layout.font_name if layout and layout.font_name else "ArialMT")
    tracking = (layout.tracking if layout else 0) * font.size / 1000
    positions = []
    x = 0
    for char in text:
        positions.append(x)
        x += font.getlength(char) + tracking
    ascent, descent = font.getmetrics()
    mask = Image.new("L", (max(1, math.ceil(x - tracking) + font.size), ascent + descent))
    draw = ImageDraw.Draw(mask)
    for char, pos in zip(text, positions):
        draw.text((round(pos), 0), char, font=font, fill=255)
    return mask.crop(mask.getbbox())


def _draw_ribbon(seal, scale, texture, mask, count, arc, *, bottom=False):
    # Inverse polar mapping bends even connected Arabic strokes continuously.
    # Along the lower arc the text reads left to right and its top faces inward.
    radius = arc.radius * scale
    height = arc.ink_height * scale
    span = arc.span * min(1, count / arc.count)
    width = max(1, round(span * radius))
    mask = mask.resize((width, max(1, round(height))), Image.Resampling.LANCZOS)
    y, x = np.indices((seal.height, seal.width), dtype=np.float32)
    dx = x - (seal.width - 1) / 2 - arc.offset[0] * scale
    dy = (seal.height - 1) / 2 + arc.offset[1] * scale - y
    angle = (np.arctan2(dx, dy) - arc.center + math.pi) % (2 * math.pi) - math.pi
    radial = np.hypot(dx, dy) - radius
    u = 0.5 + (-angle if bottom else angle) / span
    v = 0.5 + (radial if bottom else -radial) / height
    inside = (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1)
    u, v = u[inside] * (mask.width - 1), v[inside] * (mask.height - 1)
    ix, iy = u.astype(int), v.astype(int)
    jx, jy = np.minimum(ix + 1, mask.width - 1), np.minimum(iy + 1, mask.height - 1)
    fx, fy = u - ix, v - iy
    src = np.asarray(mask)
    upper = (1 - fx) * src[iy, ix] + fx * src[iy, jx]
    lower = (1 - fx) * src[jy, ix] + fx * src[jy, jx]
    dest = np.zeros(inside.shape, dtype=np.uint8)
    dest[inside] = np.rint(upper * (1 - fy) + lower * fy).astype(np.uint8)
    band = Image.fromarray(dest)
    box = band.getbbox()
    if box:
        if texture.size != seal.size:
            texture = texture.resize(seal.size, Image.Resampling.BILINEAR)
        _imprint(seal, band.crop(box), texture, box[:2])


def _regional_seal(base, layouts, name, uyghur, serial, texture, font="template"):
    seal, scale = _canvas(base)
    chinese = _split_suffix(name, ("股份有限公司", "有限责任公司", "有限公司", "分公司", "公司"))
    for line, arc in zip(chinese, layouts["zh"]):
        if line:
            _draw_characters(seal, scale, texture, line, arc, font=font)
    translated = _split_suffix(uyghur.strip(), ("چەكلىك شىركىتى", "شىركىتى"), word_boundary=True)
    for line, arc in zip(translated, layouts["ug"]):
        if line:
            _draw_ribbon(seal, scale, texture, _rtl_mask(line, arc), len(line), arc)
    if serial:
        arc = layouts["serial"][0]
        _draw_ribbon(seal, scale, texture, _serial_mask(serial, arc), len(serial), arc, bottom=True)
    return seal


def render_seal(company, style="auto", *, uyghur="", serial="", font="template", effect="template"):
    """Typeset the supplied name on a clean stamp base and return transparent PNG bytes."""
    if not isinstance(company, str):
        raise ValueError("请输入公司名称。")
    name = company.strip()
    if not 2 <= len(name) <= 48 or any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("公司名称须为 2 至 48 个可显示的字符。")
    validate_seal_style(style, uyghur, serial)
    validate_seal_font(font)
    validate_text_effect(effect)
    if style == "alternate":
        from seal_alternate import render_alternate

        seal = render_alternate(name, serial=serial, font=font, effect=effect)
    else:
        template = _read_template(_template())
        if style == "horgos" and not template.horgos:
            raise ValueError("当前 PSD 未提供霍尔果斯双语印章模板。")
        base_data = template.horgos if style == "horgos" else template.general
        path = _prepare(template.digest, base_data, style)
        texture = text_ink(effect, style)
        with Image.open(path) as base:
            if style == "horgos":
                seal = _regional_seal(base, _regional_layouts(base_data), name, uyghur, serial, texture, font)
            else:
                seal = _typeset(base, name, template.layouts, texture, font)
    # Antialiasing and compositing can leave arbitrary RGB at zero opacity.
    # Clear those hidden pixels in the actual downloadable file as well.
    seal.paste((0, 0, 0, 0), mask=seal.getchannel("A").point(lambda alpha: 255 if alpha == 0 else 0))
    buffer = io.BytesIO()
    seal.save(buffer, format="PNG")
    return buffer.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="使用 GIMP 3 导入本地印章模板")
    parser.add_argument("--prepare", required=True, action="store_true", help="预导入章底与各字数样例的排版参数")
    parser.parse_args()
    template = _read_template(_template())
    _prepare(template.digest, template.general)
    if template.horgos:
        _regional_layouts(template.horgos)
        _prepare(template.digest, template.horgos, "horgos")
    from seal_alternate import alternate_available, prepare_alternate

    if alternate_available():
        prepare_alternate()
    print("已准备：" + "、".join(style["label"] for style in list_seal_styles()))
