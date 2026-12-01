"""Local portrait and glow cutout entry point."""

import argparse
import json
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from glow import cutout_glow
from image_limits import check_source_size
from mask_tools import apply_mask_tools, validate_strokes
from material import validate_material_regions


def stroke_masks(size, strokes):
    """Paint in submission order, so the last brush wins where strokes cross."""
    if not strokes:
        return None, None
    if not isinstance(strokes, list) or len(strokes) > 128:
        raise ValueError("修补笔画格式无效")
    labels = Image.new("L", size)
    draw = ImageDraw.Draw(labels)
    width, height = size
    total_points = 0
    for stroke in strokes:
        fraction = stroke["width"]
        total_points += len(stroke["points"])
        if total_points > 8192:
            raise ValueError("修补笔画过多，请撤销部分笔画")
        if not math.isfinite(fraction) or not 0 < fraction <= 1 or not stroke["points"]:
            raise ValueError("修补笔画格式无效")
        diameter = max(1, round(fraction * min(size)))
        points = []
        for point in stroke["points"]:
            x, y = point["x"], point["y"]
            if not (0 <= x <= 1 and 0 <= y <= 1):
                raise ValueError("修补笔画超出图片范围")
            points.append((round(x * (width - 1)), round(y * (height - 1))))
        label = 2 if stroke.get("erase", False) else 1
        if len(points) > 1:
            draw.line(points, fill=label, width=diameter, joint="curve")
        before, after = (diameter - 1) // 2, diameter // 2
        for x, y in (points[0], points[-1]):
            if diameter == 1:
                draw.point((x, y), fill=label)
            else:
                draw.ellipse((x - before, y - before, x + after, y + after), fill=label)
    return labels.point(lambda v: 255 if v == 1 else 0), labels.point(lambda v: 255 if v == 2 else 0)


def read_source_image(source):
    with Image.open(source, formats=("PNG", "JPEG", "WEBP")) as opened:
        check_source_size(opened.size)
        # exif_transpose copies even an upright frame. Avoid a full-size
        # intermediate for the usual upright PNG/JPEG/WebP upload.
        opened.load()
        if opened.getexif().get(274, 1) == 1:
            return opened.convert("RGBA")
        oriented = ImageOps.exif_transpose(opened)
        return oriented if oriented.mode == "RGBA" else oriented.convert("RGBA")


def process_image(source, strokes=(), model=None, mode="glow", regions=None, *, report=None,
                  sam_engine=None, sam_box=None, sam_action=None, sam_points=None, sam_candidate=0):
    if mode not in ("auto", "portrait", "glow", "manual", "emission", "sam", "sam-point"):
        raise ValueError("请选择有效的抠图模式")
    if regions and mode not in ("auto", "portrait", "manual"):
        raise ValueError("请在自动精修、人物或手动抠图中圈选区域")
    if strokes is None:
        strokes = ()
    validate_strokes(strokes)
    validate_material_regions(regions)
    image = read_source_image(source)
    if mode in ("sam", "sam-point"):
        from interactive_sam import box_pixel_bounds
        from sam_composite import compose_selection

        if sam_engine is None or sam_action not in ("keep", "remove"):
            raise ValueError("请选择 EfficientSAM 模型和操作")
        if mode == "sam":
            box_pixel_bounds(sam_box, image.size)
            mask = sam_engine.box(sam_engine.encode(image), sam_box)
        else:
            mask = sam_engine.points(sam_engine.encode(image), sam_points, sam_candidate)
        base = compose_selection(image, None, mask, sam_action, sam_box)
        return apply_mask_tools(image, base, None, strokes)
    if mode == "auto":
        from automatic import automatic_cutout

        base = automatic_cutout(image, model, report=report)
        return apply_mask_tools(image, base, regions, strokes)
    if mode == "manual":
        return apply_mask_tools(image, image, regions, strokes, manual=True)
    if mode == "emission":
        from emission import extract_emission

        return apply_mask_tools(image, extract_emission(image), None, strokes)
    # Existing hard strokes also guide the original automatic color recovery.
    legacy = all(s.get("tool", "brush") == "brush" and s.get("opacity", 1) == 1
                 and s.get("hardness", 1) == 1 for s in strokes) and all(
        r.get("kind", "material") == "material" for r in regions or ())
    keep, remove = stroke_masks(image.size, strokes) if legacy else (None, None)
    if mode == "portrait":
        from portrait import cutout_portrait

        base = cutout_portrait(image, model, keep, remove, regions if legacy else None)
    else:
        guidance = None
        if model:
            try:
                from cutout import subject_guidance
            except ImportError as exc:
                raise ValueError("抠图模型无法加载") from exc
            guidance = subject_guidance(image, model)
        base = cutout_glow(image, guidance, keep, remove)
    return base if legacy else apply_mask_tools(image, base, regions, strokes)


def main():
    parser = argparse.ArgumentParser(description="本地人物、图标与光效抠图")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model")
    parser.add_argument("--mode", choices=("auto", "glow", "portrait", "manual", "emission", "sam", "sam-point"), default="glow")
    parser.add_argument("--sam-encoder", type=Path)
    parser.add_argument("--sam-decoder", type=Path)
    parser.add_argument("--sam-box", type=json.loads)
    parser.add_argument("--sam-points", type=json.loads)
    parser.add_argument("--sam-candidate", type=int, choices=range(3), default=0)
    parser.add_argument("--sam-action", choices=("keep", "remove"))
    parser.add_argument("--strokes", type=Path)
    parser.add_argument("--regions", type=Path)
    args = parser.parse_args()
    try:
        strokes = json.loads(args.strokes.read_text(encoding="utf-8")) if args.strokes else []
        regions = json.loads(args.regions.read_text(encoding="utf-8")) if args.regions else None
        engine = None
        if args.mode in ("sam", "sam-point"):
            from interactive_sam import EfficientSam

            if not args.sam_encoder or not args.sam_decoder:
                raise ValueError("无法加载智能框选模型，请配置 EfficientSAM 的两个模型文件")
            engine = EfficientSam(args.sam_encoder, args.sam_decoder)
        result = process_image(args.input, strokes, args.model, args.mode, regions, sam_engine=engine,
                               sam_box=args.sam_box, sam_action=args.sam_action, sam_points=args.sam_points,
                               sam_candidate=args.sam_candidate)
        result.save(args.output, format="PNG")
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, Image.DecompressionBombError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
