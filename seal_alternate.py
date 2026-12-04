"""Build the distressed round seal from the second editable PSD."""

from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
import io
import math
import os
from pathlib import Path
import re

import numpy as np
from PIL import Image, ImageChops

from preview_runtime import runtime_directory
from seal_renderer import (
    Layout, _canvas, _draw_characters, _draw_ribbon, _embedded, _ink, _measure_layout,
    _open_psd, _prepare, _serial_mask,
)
from seal_text_effects import _face_bounds, _project, set_print_passes


DEFAULT_PSD = runtime_directory() / "data" / "seals-alternate.psd"


@dataclass(frozen=True)
class AlternateTemplate:
    digest: str
    base: bytes
    layouts: tuple[Layout, ...]
    serial: Layout
    name_ink: Image.Image
    number_ink: Image.Image
    sampled_ink: Image.Image
    text_offset: tuple[float, float] = (0, 0)


def _path():
    return Path(os.environ.get("STAMP_ALTERNATE_PSD_PATH") or DEFAULT_PSD).resolve()


def alternate_available():
    return _path().is_file()


def _layer(document, name, kind):
    for layer in document.descendants():
        if layer.kind == kind and layer.name == name:
            return layer
    raise ValueError(f"斑驳圆章模板缺少「{name}」图层。")


def _fill(layer):
    style = layer.engine_dict["StyleRun"]["RunArray"][0]["StyleSheet"]["StyleSheetData"]
    return tuple(round(255 * float(v)) for v in style["FillColor"]["Values"][1:4])


def _overprint(rgb, opacity):
    # A normal impression printed on white followed by an aligned Multiply copy.
    color = np.asarray(rgb, dtype=np.float32) / 255
    color *= 1 - opacity * (1 - color)
    alpha = 1 - color.min(axis=2, keepdims=True)
    pigment = 1 - (1 - color) / np.maximum(alpha, 1e-6)
    out = np.concatenate((pigment, alpha), axis=2)
    pixels = np.clip(np.rint(out * 255), 0, 255).astype(np.uint8)
    pixels[pixels[:, :, 3] == 0] = 0
    return Image.fromarray(pixels)


def _sample_ink(texture, opacity, seed):
    # A closed border of solid ink excludes edges of the original scanned
    # shapes while retaining lighter flecks within each sample.
    raw = np.asarray(texture)
    dense = ((raw[:, :, 3] > 235) & (raw[:, :, 1] < 221)
             & (raw[:, :, 0].astype(np.int16) - raw[:, :, 1] > 25))
    swatches = []
    size = 14
    for y in range(0, texture.height - size + 1, size):
        for x in range(0, texture.width - size + 1, size):
            region = dense[y:y+size, x:x+size]
            if region[[0, -1], :].all() and region[:, [0, -1]].all() and region.mean() > .92:
                swatches.append(raw[y:y+size, x:x+size, :3])
    if not swatches:
        raise ValueError("无法从斑驳圆章模板提取文字印泥纹理。")
    # Mixing source patches at native scale makes the texture transferable to
    # other stamp shapes without exporting a star, ring or lettering.
    rng = np.random.default_rng(seed)
    tiles = math.ceil(400 / size)
    field = np.empty((tiles * size, tiles * size, 3), dtype=np.uint8)
    for row in range(tiles):
        for col in range(tiles):
            patch = swatches[rng.integers(len(swatches))]
            y, x = row * size, col * size
            field[y:y+size, x:x+size] = np.rot90(patch, rng.integers(4))
    return _overprint(field[:400, :400], opacity).resize((800, 800), Image.Resampling.BICUBIC)


def _text_inks(text, placed, duplicate, name_layer, numbers, ring, seed):
    clipped = _layer(text, "贴图", "pixel")
    if (not clipped.clipping or duplicate.blend_mode.value != b"mul "
            or tuple(placed.smart_object.transform_box) != tuple(duplicate.smart_object.transform_box)):
        raise ValueError("斑驳圆章的文字贴图或正片叠底图层与模板不符。")
    texture = clipped.topil().convert("RGBA")
    opacity = duplicate.opacity / 255
    fill = _fill(name_layer)
    field = Image.new("RGBA", text.size, fill + (255,))
    field.alpha_composite(texture, clipped.offset)
    projected = _project(field.convert("RGB"), placed, ring.size, fill)
    box = _face_bounds(ring)
    field = _overprint(projected, opacity).crop(box)
    name_ink = field.resize((800, 800), Image.Resampling.BILINEAR)
    number_ink = _overprint(Image.new("RGB", (1, 1), _fill(numbers)), opacity)
    fields = (name_ink, number_ink.resize((800, 800)), _sample_ink(texture, opacity, seed))
    passes = [placed, duplicate]
    return tuple(set_print_passes(ink, passes, 800 / (box[2] - box[0])) for ink in fields)


@lru_cache(maxsize=1)
def _read_template(path, file_size, modified_ns):
    # The stat fields invalidate this entry when an administrator replaces the file.
    with path.open("rb") as src:
        digest = hashlib.file_digest(src, "sha256").hexdigest()
        src.seek(0)
        document = _open_psd(src)
    if len(document) != 1:
        raise ValueError("无法识别斑驳圆章的智能对象。")
    base_data = _embedded(document[0])
    base = _open_psd(io.BytesIO(base_data))
    # The scan has a baked-in sample inscription. Reject a different layout
    # instead of applying this template's ring/star isolation to arbitrary art.
    if (base.size != (459, 459) or _layer(base, "图层 0", "pixel").bbox != (0, 0, 459, 459)
            or _layer(base, "椭圆 1 拷贝", "shape").bbox != (44, 44, 414, 414)):
        raise ValueError("斑驳圆章扫描底图的版式与模板不符。")
    text_layer = _layer(base, "图层 2 拷贝 2", "smartobject")
    text = _open_psd(io.BytesIO(_embedded(text_layer)))
    x1, y1, x2, y2, x3, y3, *_ = text_layer.smart_object.transform_box
    scale = math.hypot(x2 - x1, y2 - y1) / text.width
    rotation = math.atan2(y2 - y1, x2 - x1)
    ring = _layer(base, "图层 0", "pixel")
    left, top, right, bottom = _face_bounds(ring)
    offset = ((x1 + x3 - left - right) / 2, (y1 + y3 - top - bottom) / 2)
    layouts = []
    for n in range(10, 17):
        layout = _measure_layout(_layer(text, f"{n}个字", "type"), n, text.size, scale, regional=True)
        layouts.append(replace(layout, center=layout.center + rotation))
    numbers = _layer(text, "数字列", "type")
    serial = _measure_layout(numbers, len(numbers.text.strip()), text.size, scale, regional=True, bottom=True)
    duplicate = _layer(base, "图层 2 拷贝 3", "smartobject")
    inks = _text_inks(text, text_layer, duplicate, _layer(text, "12个字", "type"), numbers,
                      ring, int(digest[:8], 16))
    return AlternateTemplate(digest, base_data, tuple(layouts), replace(serial, center=serial.center + rotation),
                             *inks, offset)


def _template():
    path = _path()
    try:
        stat = path.stat()
        return _read_template(path, stat.st_size, stat.st_mtime_ns)
    except OSError as exc:
        raise ValueError("无法读取斑驳圆章模板，请检查 data/seals-alternate.psd。") from exc


def clean_face(image):
    """Keep only the original distressed ring and the corrected center star."""
    if image.size != (459, 459):
        raise ValueError("斑驳圆章的章底尺寸与模板不符。")
    rgba = np.array(image.convert("RGBA"))
    y, x = np.ogrid[:459, :459]
    radius_squared = (x - 229) ** 2 + (y - 229) ** 2
    # In the embedded 459 px face the star ends at radius 68, the sample
    # lettering spans 96–181, and the distressed ring spans 186–203.
    keep = (radius_squared <= 75 ** 2) | ((radius_squared >= 185 ** 2) & (radius_squared <= 204 ** 2))
    rgba[~keep] = 0
    face = _ink(Image.fromarray(rgba))
    if not (395 <= face.width <= 410 and 395 <= face.height <= 410):
        raise ValueError("无法从斑驳圆章模板中分离完整章圈。")
    return face


def prepare_alternate():
    template = _template()
    return _prepare(template.digest, template.base, "alternate")


def distressed_ink():
    """A reusable ink field sampled from the PSD's clipped texture."""
    return _template().sampled_ink


def render_alternate(name: str, *, serial: str = "", font="template", effect="template") -> Image.Image:
    if not isinstance(serial, str) or (serial and not re.fullmatch(r"[0-9]{1,18}", serial)):
        raise ValueError("印章编号须为 1 至 18 位半角数字。")
    template = _template()
    with Image.open(_prepare(template.digest, template.base, "alternate")) as base:
        seal, scale = _canvas(base)
    if effect in ("template", "distressed"):
        texture, number_texture = template.name_ink, template.number_ink
    else:
        from seal_renderer import text_ink
        texture = number_texture = text_ink(effect, "alternate")
    layout = min(template.layouts, key=lambda candidate: abs(candidate.count - len(name)))
    if serial:
        # The longest name profiles approach the bottom of the ring. Leave
        # a clear angular gap on both sides of the requested number.
        digits_span = template.serial.span * min(1, len(serial) / template.serial.count)
        available = math.tau - digits_span - math.radians(12)
        name_ratio = min(1, len(name) / layout.count)
        if layout.span * name_ratio > available:
            layout = replace(layout, span=available / name_ratio)
    # The parent PSD places the text object slightly above the center of the ring.
    # Offset the ink sampling first so that its texture remains in page coordinates.
    dx, dy = (round(v * scale) for v in template.text_offset)
    lettering = Image.new("RGBA", seal.size)
    texture = ImageChops.offset(texture, -dx, -dy)
    _draw_characters(lettering, scale, texture, name, layout, font=font)
    if serial:
        number_texture = ImageChops.offset(number_texture, -dx, -dy)
        _draw_ribbon(lettering, scale, number_texture, _serial_mask(serial, template.serial),
                     len(serial), template.serial, bottom=True)
    seal.alpha_composite(lettering, (dx, dy))
    return seal
