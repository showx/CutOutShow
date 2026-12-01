"""Apply a suggested point or box selection to the original straight RGBA pixels."""

import io
import json

from PIL import Image, ImageChops, UnidentifiedImageError

from glow_cli import read_source_image
from image_limits import check_source_size
from interactive_sam import box_pixel_bounds


class SamSourceExpired(ValueError):
    """The image embedding and its source have been replaced by another tab."""


def compose_selection(source, base, mask, action, box=None):
    if action not in ("keep", "remove") or mask.size != source.size or (base and base.size != source.size):
        raise ValueError("框选与当前图片不匹配，请重新选区")
    bounds = box_pixel_bounds(box, source.size) if box is not None else mask.getbbox()
    if bounds is None:
        if base is not None:
            return base.copy()
        return source.copy() if action == "remove" else Image.new("RGBA", source.size)
    patch = mask.crop(bounds)
    if action == "remove":
        output = (base if base is not None else source).copy()
        output.paste((0, 0, 0, 0), bounds, patch)
        return output
    output = base.copy() if base is not None else Image.new("RGBA", source.size)
    original = source.crop(bounds)
    if base is not None:
        # Only restore missing coverage. Existing opaque or equally translucent
        # foreground can have a carefully decontaminated color of its own.
        gained = ImageChops.subtract(original.getchannel("A"), base.crop(bounds).getchannel("A"))
        patch = ImageChops.darker(patch, gained.point([0] + [255] * 255))
    output.paste(original, bounds, patch)
    return output


def compose_request(stream, length, lookup_source):
    """Read a short JSON line and its length-delimited image parts from loopback."""
    line = stream.readline(min(length, 8192))
    if not line.endswith(b"\n"):
        raise ValueError("框选提交信息不完整")
    header = json.loads(line)
    if not isinstance(header, dict):
        raise ValueError("框选提交格式无效")
    sizes = [header.get(k) for k in ("sourceBytes", "baseBytes", "maskBytes")]
    limits = (32 << 20, 96 << 20, 32 << 20)
    if not all(type(n) is int and 0 <= n <= limit for n, limit in zip(sizes, limits)):
        raise ValueError("框选图片大小无效")
    source_size, base_size, mask_size = sizes
    kind = header.get("base")
    if (not mask_size or length != len(line) + sum(sizes) or kind not in ("empty", "source", "file")
            or bool(base_size) != (kind == "file")):
        raise ValueError("框选提交格式无效")

    def read_part(n):
        data = stream.read(n)
        if len(data) != n:
            raise ValueError("图片数据不完整，请重试")
        return io.BytesIO(data)

    try:
        source = read_source_image(read_part(source_size)) if source_size else lookup_source(header.get("id"))
        if source is None:
            raise SamSourceExpired("原图缓存已更新")
        if not source_size:
            check_source_size(source.size)
        base = source if kind == "source" else None
        if kind == "file":
            base = read_source_image(read_part(base_size))
        with Image.open(read_part(mask_size), formats=("PNG",)) as mask:
            if mask.mode not in ("1", "L") or mask.size != source.size:
                raise ValueError("框选与当前图片不匹配，请重新选区")
            # EfficientSAM returns a binary selection. Use it as a pixel gate,
            # leaving the source and base's own feathering and colors intact.
            gate = mask.convert("L").point([0] * 128 + [255] * 128)
            output = compose_selection(source, base, gate, header.get("action"), header.get("box"))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取框选图片，请重新导入") from exc
    result = io.BytesIO()
    output.save(result, format="PNG", compress_level=1)
    return result.getvalue()
