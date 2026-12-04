"""Rebuild the PSD's clipped ink fields without reading any sample glyph raster."""

from functools import lru_cache
import io

import numpy as np
from PIL import Image
from psd_tools import PSDImage
from psd_tools.composite.adjustments import apply_levels
from psd_tools.composite.blend import hard_light, hsl2rgb
from psd_tools.constants import ColorMode, Tag


def _layer(document, name, kind):
    for layer in document.descendants():
        if layer.name == name and layer.kind == kind:
            return layer
    raise ValueError(f"印章模板缺少文字墨效图层「{name}」。")


def _fill(document):
    layer = next(layer for layer in document.descendants() if layer.kind == "type")
    style = layer.engine_dict["StyleRun"]["RunArray"][0]["StyleSheet"]["StyleSheetData"]
    return tuple(round(255 * float(v)) for v in style["FillColor"]["Values"][1:4])


def _coverage(layer, size, origin=(0, 0)):
    mask = layer.mask
    if not mask or mask.disabled:
        return layer.opacity / 255
    image = mask.topil()
    if image is None:
        return (layer.opacity / 255) * (mask.background_color / 255)
    field = Image.new("L", size, mask.background_color)
    field.paste(image, (mask.left - origin[0], mask.top - origin[1]))
    return np.asarray(field, dtype=np.float32)[:, :, None] * (layer.opacity / 65025)


def _adjust(field, layer):
    if not layer.visible:
        return field
    rgb = np.asarray(field, dtype=np.float32) / 255
    if layer.kind == "levels":
        adjusted = apply_levels(rgb, ColorMode.RGB, layer)
    else:
        # This PSD enables Colorize. Its saved master hue/saturation values
        # are inactive. Colorize fixes hue/saturation and retains HSL lightness.
        if not layer.enable_colorization:
            raise ValueError("通用圆章的文字着色图层与模板不符。")
        hue, saturation, lightness = layer.colorization
        hsl = np.empty_like(rgb)
        hsl[:, :, 0] = (hue / 360) % 1
        hsl[:, :, 1] = saturation / 100
        luminance = (rgb.min(axis=2) + rgb.max(axis=2)) / 2
        hsl[:, :, 2] = luminance * (1 - abs(lightness) / 100) + max(lightness, 0) / 100
        adjusted = hsl2rgb(hsl)
    rgb = rgb + (adjusted - rgb) * _coverage(layer, field.size)
    return Image.fromarray(np.clip(np.rint(rgb * 255), 0, 255).astype(np.uint8))


def _project(field, placed, canvas_size, fill):
    x1, y1, x2, y2, _, _, x4, y4 = placed.smart_object.transform_box
    affine = [[(x2 - x1) / field.width, (x4 - x1) / field.height, x1],
              [(y2 - y1) / field.width, (y4 - y1) / field.height, y1], [0, 0, 1]]
    return field.transform(canvas_size, Image.Transform.AFFINE, np.linalg.inv(affine)[:2].flatten(),
                           Image.Resampling.BICUBIC, fillcolor=fill)


def _face_bounds(ring):
    # The GIMP importer uses the same red/chroma and density thresholds.
    rgba = np.asarray(ring.topil().convert("RGBA"), dtype=np.float32) / 255
    rgb = rgba[:, :, :3]
    chroma = rgb[:, :, 0] - rgb[:, :, 1:].min(axis=2)
    density = (1 - rgb.min(axis=2)) * rgba[:, :, 3]
    # The generic PSD's parent mask erases a strip alongside the right rim.
    # Its cached smart-object thumbnail alone is ten pixels wider than GIMP's face.
    layer = ring
    while getattr(layer, "parent", None) is not None:
        coverage = _coverage(layer, ring.size, ring.offset)
        density *= coverage if np.isscalar(coverage) else coverage[:, :, 0]
        layer = layer.parent
    bbox = Image.fromarray((chroma > .025) & (density > .08)).getbbox()
    if not bbox:
        raise ValueError("文字效果找不到章圈的位置。")
    return tuple(value + ring.offset[i % 2] for i, value in enumerate(bbox))


def face_center(document, layer_name):
    left, top, right, bottom = _face_bounds(_layer(document, layer_name, "smartobject"))
    return (left + right) / 2, (top + bottom) / 2


def _transparent_ink(field, ring):
    # Preserve native color on white while letting document type show through.
    field = field.crop(_face_bounds(ring)).resize((800, 800), Image.Resampling.BICUBIC)
    rgb = np.asarray(field, dtype=np.float32) / 255
    alpha = 1 - rgb.min(axis=2, keepdims=True)
    pigment = 1 - (1 - rgb) / np.maximum(alpha, 1e-6)
    rgba = np.concatenate((pigment, alpha), axis=2)
    pixels = np.clip(np.rint(rgba * 255), 0, 255).astype(np.uint8)
    pixels[pixels[:, :, 3] == 0] = 0
    return Image.fromarray(pixels)


def set_print_passes(ink, layers, scale):
    """Read the two registered smart-object print passes in output pixels."""
    radii = []
    for layer in layers:
        placed = layer.tagged_blocks.get_data(Tag.SMART_OBJECT_LAYER_DATA1).data
        filters = placed.get(b"filterFX", {})
        gaussian = []
        if filters.get(b"enab"):
            gaussian = [item for item in filters[b"filterFXList"] if item[b"enab"]
                        and int(item[b"filterID"]) == int.from_bytes(b"GsnB", "big")]
        radii.append(float(gaussian[0][b"Fltr"][b"Rds "]) * scale if gaussian else 0)
    ink.info["print_passes"] = (tuple(radii), layers[1].blend_mode.value, layers[1].opacity / 255)
    # The saved type smart object was rasterized at its own resolution, before
    # its parent transform and the two independent smart filters.
    placed = layers[0]
    data = placed.tagged_blocks.get_data(Tag.SMART_OBJECT_LAYER_DATA1).data
    x1, y1, x2, y2, *_ = placed.smart_object.transform_box
    width = float(data[b"Sz  "][b"Wdth"])
    ink.info["native_pixel"] = scale * np.hypot(x2 - x1, y2 - y1) / width
    return ink


@lru_cache(maxsize=1)
def overprint_ink(base_data):
    face = PSDImage.open(io.BytesIO(base_data))
    group = _layer(face, "组 1", "group")
    copies = [layer for layer in group if layer.visible and layer.kind == "smartobject" and layer.name == "字"]
    if len(copies) != 2 or any(layer.blend_mode.value != b"norm" for layer in copies):
        raise ValueError("通用圆章缺少原稿中两层同位叠印文字。")
    placed = copies[0]
    doc = PSDImage.open(io.BytesIO(placed.smart_object.data))
    texture = _layer(doc, "图层 1 拷贝 6", "pixel")
    if not texture.clipping:
        raise ValueError("通用圆章缺少文字剪贴纹理。")
    fill = _fill(doc)
    field = Image.new("RGBA", doc.size, fill + (255,))
    field.alpha_composite(texture.topil().convert("RGBA"), texture.offset)
    field = _adjust(field.convert("RGB"), _layer(doc, "色阶 1 拷贝 4", "levels"))
    field = _project(field, placed, face.size, fill)
    for layer in [_layer(face, "色阶 1", "levels"), _layer(face, "色相/饱和度 1", "huesaturation"),
                  _layer(face, "色阶 2", "levels")]:
        field = _adjust(field, layer)
    ring = _layer(face, "环", "smartobject")
    result = _transparent_ink(field, ring)
    left, _, right, _ = _face_bounds(ring)
    return set_print_passes(result, copies, result.width / (right - left))


@lru_cache(maxsize=1)
def grain_ink(base_data):
    face = PSDImage.open(io.BytesIO(base_data))
    texture = _layer(face, "图层 4", "smartobject")
    if not texture.clipping or texture.blend_mode.value != b"hLit":
        raise ValueError("双语章模板缺少原稿中的强光剪贴颗粒。")
    field = Image.new("RGB", face.size, _fill(face))
    projected = Image.new("RGBA", face.size)
    projected.alpha_composite(texture.topil().convert("RGBA"), texture.offset)
    rgba = np.asarray(projected, dtype=np.float32) / 255
    base = np.asarray(field, dtype=np.float32) / 255
    coverage = rgba[:, :, 3:] * _coverage(texture, face.size)
    rgb = base + (hard_light(base, rgba[:, :, :3]) - base) * coverage
    field = Image.fromarray(np.clip(np.rint(rgb * 255), 0, 255).astype(np.uint8))
    field = _adjust(field, _layer(face, "色阶 4", "levels"))
    return _transparent_ink(field, _layer(face, "图层 3", "smartobject"))
