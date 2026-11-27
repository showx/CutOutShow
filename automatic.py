"""Choose a local matting method from the source and compare subject predictions."""

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps

from auto_edges import auto_chroma_cutout, refine_auto_edges
from auto_glints import recover_local_glints
from auto_material import refine_auto_material
from auto_recover import recover_attached
from glow import _background, _matte_on_background, _opacity_guide, _small_copy
from portrait import _apply_matte, _damaged_alpha, _fit_size, _model_input


def _uniform_plate(preview):
    backdrop = _background(preview)
    if backdrop is None:
        return None
    color, noise = backdrop
    delta = np.max(abs(np.asarray(preview)[:, :, :3].astype(np.float32) - color), axis=2)
    close = delta <= max(9, 2.5 * noise)
    sides = (close[0], close[-1], close[:, 0], close[:, -1])
    if (np.mean(close) < .18 or np.mean(np.concatenate(sides)) < .83 or
            sum(np.mean(side) > .65 for side in sides) < 3):
        return None
    return backdrop


def _plate_cutout(image, preview, backdrop, has_model):
    color, noise = backdrop
    signal = np.max(abs(np.asarray(preview)[:, :, :3].astype(np.float32) - color), axis=2)
    visible = signal > max(10, noise * 3)
    if not np.any(visible) and signal.max() <= max(2, 2 * noise):
        return Image.new("RGBA", image.size), "整张图与底色一致，已生成透明画布"
    protect = _opacity_guide(None, preview, color, noise)
    solid = np.asarray(protect) > 180
    # Demand a graded transition as well as a lack of solid material. A flat
    # dim-colored logo can have the same peak brightness as a soft light.
    if np.any(visible):
        levels = signal[visible]
        interior = solid[visible].mean()
        gradated = np.unique((levels / 4).astype(np.uint8)).size >= 8
        mids = np.mean((levels > 12) & (levels < .7 * np.percentile(levels, 98)))
        rgb = np.asarray(preview)[:, :, :3].astype(np.float32)
        change = (rgb[visible] - color).mean(axis=1)
        one_direction = min(np.mean(change > 14), np.mean(change < -14)) < .065
        quiet_plate = noise <= 3 or (color.max() < 44 and noise <= 7)
        if quiet_plate and one_direction and interior < .07 and gradated and mids > .22:
            return _matte_on_background(image, backdrop, exact_range=True), "纯色底柔光，已还原渐隐边缘和光色"
    chroma = auto_chroma_cutout(image)
    if chroma is not None:
        return chroma, "已自动取底色并清理与背景相连的染边"
    if color.max() < 44 or not has_model:
        return _matte_on_background(image, backdrop, protect), "已按纯色底分离主体，并保留实体内的细节"
    return None


def _review_areas(difference):
    """Locate separated peaks of disagreement using normalized source coordinates."""
    field = np.asarray(difference.resize(_fit_size(difference.size, 112), Image.Resampling.BOX),
                       dtype=np.float32) / 255
    h, w = field.shape
    bw, bh = min(w, max(1, round(w * .32))), min(h, max(1, round(h * .25)))
    areas = []
    for _ in range(3):
        integral = np.pad(field, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        windows = (integral[bh:, bw:] - integral[:-bh, bw:] -
                   integral[bh:, :-bw] + integral[:-bh, :-bw])
        y, x = np.unravel_index(np.argmax(windows), windows.shape)
        if windows[y, x] < bw * bh * .10:
            break
        areas.append(dict(x=float(x/w), y=float(y/h), width=bw/w, height=bh/h))
        field[max(0, y-bh//4):min(h,y+bh+bh//4), max(0,x-bw//4):min(w,x+bw+bw//4)] = 0
    return areas


def _overlap(first, alternate):
    a, b = np.asarray(first) > 127, np.asarray(alternate) > 127
    return np.count_nonzero(a ^ b) / max(1, np.count_nonzero(a | b))


def _small_removals(mask, max_area):
    # Only adopt a second view's subtraction in bounded pockets. An entire
    # sleeve or an accessory can vanish from a model when the framing changes.
    size = _fit_size(mask.size, 224)
    reduced = mask.resize(size, Image.Resampling.BOX).point(lambda a: 255 if a > 100 else 0)
    accepted = np.zeros((size[1], size[0]), np.uint8)
    pixels = np.array(reduced, copy=True)
    for y, x in zip(*np.nonzero(pixels)):
        if pixels[y, x] == 0:
            continue
        component = []
        pending = [(y, x)]
        pixels[y, x] = 0
        while pending:
            cy, cx = pending.pop()
            component.append((cy, cx))
            for ny, nx in ((cy-1,cx), (cy+1,cx), (cy,cx-1), (cy,cx+1)):
                if 0 <= nx < size[0] and 0 <= ny < size[1] and pixels[ny,nx]:
                    pixels[ny,nx] = 0
                    pending.append((ny,nx))
        # A cropped sleeve or hem can look like a small separate piece. Its
        # true size extends outside the canvas, so this size test cannot tell.
        touches_border = any(cy in (0, size[1] - 1) or cx in (0, size[0] - 1)
                             for cy, cx in component)
        if not touches_border and len(component) <= max_area * pixels.size:
            ys, xs = zip(*component)
            accepted[ys, xs] = 255
    return Image.fromarray(accepted).filter(ImageFilter.MaxFilter(3)).resize(mask.size, Image.Resampling.BILINEAR)


def _predict_subject(image, model, report):
    try:
        from cutout import forward_mask, model_side, open_subject_session
    except ImportError as exc:
        raise ValueError("抠图模型无法加载") from exc
    side = model_side(str(model))
    rgb = image.convert("RGB")
    working = rgb.resize(_fit_size(image.size, side), Image.Resampling.LANCZOS)
    session = open_subject_session(model)

    def predict(view):
        values = forward_mask(session, view, str(model))
        return Image.fromarray(np.rint(values * 255).astype(np.uint8))

    first = predict(working)
    if max(working.size) / min(working.size) > 1.12:
        alternate = predict(working.resize((side, side), Image.Resampling.LANCZOS)).resize(working.size, Image.Resampling.LANCZOS)
    else:
        alternate = ImageOps.mirror(predict(ImageOps.mirror(working)))
    conflict = _overlap(first, alternate)
    areas = _review_areas(ImageChops.difference(first, alternate))
    matte = first
    review = ""
    if conflict > .055:
        # Suppress distracting distant scenery in a third view. A wide soft
        # collar keeps nearby original colors and lets missing foreground return.
        small = alternate.resize(_fit_size(alternate.size, 512), Image.Resampling.BILINEAR)
        radius = max(1, round(min(small.size) * .025))
        collar = small.filter(ImageFilter.MaxFilter(2 * radius + 1)).filter(
            ImageFilter.GaussianBlur(max(1, min(small.size) * .085)))
        collar = collar.point(lambda v: round(41 + 214 * min(1, v / 128))).resize(working.size, Image.Resampling.BILINEAR)
        contextual = predict(Image.composite(working, Image.new("RGB", working.size, (124,124,124)), collar))
        broad = np.mean(np.asarray(first) > 127) > .73
        if broad and conflict > .42 and np.mean(np.asarray(contextual) > 127) > .03:
            matte = contextual
        else:
            added = ImageChops.lighter(first, ImageChops.darker(alternate, contextual))
            lower = ImageChops.darker(added, ImageChops.lighter(alternate, contextual))
            removed = ImageChops.subtract(first, lower)
            matte = Image.composite(lower, added, _small_removals(removed, .022))
        if conflict > .25:
            review = "不同取景下的主体范围差异较大，请对照原图检查饰物、轮廓和背景归属。"
        elif areas:
            review = "局部轮廓的识别结果有分歧，可放大标记处与原图对照。"
    if np.mean(np.asarray(matte) > 127) < .002:
        review = "可靠的主体轮廓很少，建议在原图上用保留路径指出要留下的内容。"
    report.update(review=review, areas=areas)
    base = _apply_matte(image, rgb, matte.resize(image.size, Image.Resampling.LANCZOS))
    return base, conflict


def _existing_alpha(image, model, details):
    # A failed white-background key can leave a widespread near-white translucent
    # plate while also fading the subject. Screen for both symptoms before using
    # the model; ordinary soft PNG edges and authored fog should pass through.
    sample = np.asarray(image.resize(_fit_size(image.size, 448), Image.Resampling.NEAREST))
    alpha = sample[:, :, 3]
    faint = (alpha > 0) & (alpha <= 64)
    chroma = np.ptp(sample[:, :, :3], axis=2)
    suspicious = (np.mean(alpha == 0) > .025 and faint.mean() > .14 and
                  np.mean(sample[:, :, :3].min(axis=2)[faint] >= 240) > .74 and
                  np.mean((alpha >= 64) & (alpha < 180) & (chroma > 35)) > .012 and
                  np.mean((alpha >= 235) & (chroma > 35)) > .015)
    if suspicious and model:
        try:
            from cutout import subject_guidance
        except ImportError as exc:
            raise ValueError("抠图模型无法加载") from exc
        composite = _model_input(image)
        values = subject_guidance(composite, model)
        matte = Image.fromarray(np.rint(255 * values).astype(np.uint8))
        if _damaged_alpha(image.getchannel("A"), matte):
            details["review"] = "原图已有半透明像素，建议对照浅底和深底检查颜色与边缘。"
            return _apply_matte(image, composite, matte), "已识别大片白底残留和褪淡主体，按本地模型修复透明度"
    if suspicious and not model:
        details["review"] = "检测到可能残留的半透明白底，可配置本地人物模型后再次运行。"
    return image, "已沿用原图透明度，保留现有的细边和半透明层次"


def automatic_cutout(image, model=None, *, report=None):
    """Return original-size straight RGBA. User overrides are applied by the caller."""
    image = image if image.mode == "RGBA" else image.convert("RGBA")
    details = {"strategy": "", "review": "", "areas": []}
    if image.getchannel("A").getextrema()[0] < 255:
        result, strategy = _existing_alpha(image, model, details)
    else:
        preview = _small_copy(image)
        plate = _uniform_plate(preview)
        flat = _plate_cutout(image, preview, plate, bool(model)) if plate is not None else None
        if flat is not None:
            result, strategy = flat
        else:
            if not model:
                raise ValueError("复杂背景的自动精修需要本地人物模型，可切换手动抠图")
            result, conflict = _predict_subject(image, model, details)
            strategy = "已从不同取景复核主体，并按原图细化边缘"
            result = refine_auto_edges(image, result)
            if conflict < .42:
                recovered = recover_attached(image, result)
                if recovered is not result:
                    strategy += "，已补回相连的前景细节"
                result = recovered
            for refine, label in ((refine_auto_material, "疑似透纱已调整透明度"),
                                  (recover_local_glints, "已补回与主体相邻的局部光晕")):
                refined = refine(image, result)
                if refined is not result and ImageChops.difference(refined.getchannel("A"), result.getchannel("A")).getbbox():
                    strategy += "，" + label
                result = refined
    details["strategy"] = strategy
    if report is not None:
        report.update(details)
    return result
