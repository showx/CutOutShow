import io
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from glow_cli import process_image
from mask_tools import apply_mask_tools, validate_strokes
from material import validate_material_regions


def point(x, y):
    return {"x": x, "y": y}


def rect(kind, x0, y0, x1, y1, **kwargs):
    return {"kind": kind, "points": [point(x0, y0), point(x1, y0), point(x1, y1), point(x0, y1)], **kwargs}


def stroke(x=0.5, y=0.5, width=0.3, **kwargs):
    return {"points": [point(x, y)], "width": width, **kwargs}


def process(image, **kwargs):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    stream.seek(0)
    return process_image(stream, **kwargs)


class ManualCutoutTest(unittest.TestCase):
    def test_soft_brush_builds_up_per_stroke_and_preserves_straight_rgba(self):
        source = Image.new("RGBA", (101, 101), (248, 128, 49, 164))
        erase = stroke(erase=True, width=0.5, hardness=0.2, opacity=0.5)
        erase["points"] *= 20
        first = process(source, mode="manual", strokes=[erase])
        twice = process(source, mode="manual", strokes=[erase, erase])
        self.assertEqual(first.getpixel((50, 50)), (248, 128, 49, 82))
        self.assertEqual(twice.getpixel((50, 50)), (248, 128, 49, 41))
        self.assertGreater(first.getpixel((67, 50))[3], 82)
        self.assertLess(first.getpixel((67, 50))[3], 164)
        self.assertEqual(first.getpixel((10, 50)), source.getpixel((10, 50)))
        restore = stroke(width=0.1, opacity=1)
        self.assertEqual(
            process(source, mode="manual", strokes=[erase, restore]).getpixel((50, 50)),
            source.getpixel((50, 50)),
        )
        self.assertEqual(
            process(source, mode="manual", strokes=[restore, erase]).getpixel((50, 50)),
            first.getpixel((50, 50)),
        )

    def test_paths_union_and_hole_with_last_brush_override(self):
        source = Image.new("RGBA", (101, 101), (67, 110, 215, 190))
        regions = [
            rect("keep", 0.1, 0.1, 0.4, 0.4),
            rect("keep", 0.55, 0.15, 0.9, 0.8),
            rect("remove", 0.65, 0.3, 0.8, 0.5),
        ]
        out = process(
            source, mode="manual", model="unused", regions=regions, strokes=[stroke(0.7, 0.4, 0.03)]
        )
        self.assertEqual(out.getpixel((20, 20)), source.getpixel((20, 20)))
        self.assertEqual(out.getpixel((75, 65)), source.getpixel((75, 65)))
        self.assertEqual(out.getpixel((50, 50))[3], 0)
        self.assertEqual(out.getpixel((77, 40))[3], 0)
        self.assertEqual(out.getpixel((70, 40)), source.getpixel((70, 40)))
        self.assertTrue(0 < out.getpixel((10, 20))[3] < 190)
        partial = process(source, mode="manual", regions=[rect("keep", 0.1, 0.1, 0.4, 0.4, strength=0.5)])
        self.assertIn(partial.getpixel((20, 20))[3], (95, 96))
        self.assertEqual(partial.getpixel((50, 20))[3], 0)

    def test_single_pixel_brush_and_mixed_tools_in_model_free_modes(self):
        source = Image.new("RGBA", (31, 31), (3, 3, 3, 255))
        source.putpixel((15, 15), (244, 210, 34, 255))
        for mode in ("manual", "emission"):
            with self.subTest(mode):
                out = process(
                    source,
                    mode=mode,
                    model="unused",
                    strokes=[stroke(width=0.001, erase=True), stroke(width=0.001, opacity=0.5)],
                )
                self.assertEqual(out.getpixel((15, 15)), (244, 210, 34, 128))
        wand = stroke(x=0, y=0, tool="wand", erase=True)
        out = process(source, mode="manual", strokes=[wand, stroke(x=0.2, y=0.2, opacity=0.5)])
        self.assertEqual(out.getpixel((30, 30))[3], 0)
        self.assertEqual(out.getpixel((15, 15)), source.getpixel((15, 15)))
        self.assertEqual(out.getpixel((6, 6)), (3, 3, 3, 128))

    def test_invalid_guides_and_mode(self):
        for item in (
            stroke(tool="pen"),
            stroke(hardness=True),
            stroke(opacity=float("nan")),
            stroke(tool="wand"),
            stroke(tool="wand", erase=True, points=[point(0, 0)] * 2),
        ):
            with self.assertRaises(ValueError):
                validate_strokes([item])
        with self.assertRaises(ValueError):
            validate_material_regions([rect("other", 0.1, 0.2, 0.8, 0.9)])
        for mode in ("emission", "glow", "unknown"):
            with self.assertRaises(ValueError):
                process(Image.new("RGBA", (10, 10)), mode=mode, regions=[rect("keep", 0, 0, 1, 1)])


class ColorAwareBrushTest(unittest.TestCase):
    def test_background_eraser_keeps_first_sample_and_respects_brush(self):
        paper = (32, 162, 93, 220)
        red = (221, 37, 56, 255)
        source = Image.new("RGBA", (101, 101), paper)
        source.paste(red, (52, 0, 101, 101))
        source.paste((38, 162, 93, 220), (36, 30, 41, 55))
        guide = stroke(tool="background-erase", erase=True, opacity=.5, tolerance=0,
                       points=[point(.42, .32), point(.56, .61)])
        result = process(source, mode="manual", strokes=[guide])
        self.assertEqual(result.getpixel((44, 42)), (*paper[:3], 110))
        self.assertEqual(result.getpixel((54, 53)), red)
        self.assertEqual(result.getpixel((38, 40)), source.getpixel((38, 40)))
        self.assertEqual(result.getpixel((4, 42)), source.getpixel((4, 42)))
        guide["tolerance"] = .03
        result = process(source, mode="manual", strokes=[guide])
        self.assertEqual(result.getpixel((38, 40)), (38, 162, 93, 110))
        with self.assertRaises(ValueError):
            validate_strokes([stroke(tool="background-erase")])

    def test_quick_tracks_local_colors_and_skips_disconnected_island(self):
        top, bottom, blue = (187, 96, 38, 255), (118, 52, 74, 180), (27, 52, 184, 255)
        source = Image.new("RGBA", (101, 101), top)
        source.paste(bottom, (0, 50, 101, 101))
        source.paste(blue, (53, 0, 101, 101))
        source.paste(bottom, (55, 58, 58, 62))
        source.putpixel((46, 62), (*bottom[:3], 0))
        guide = stroke(tool="quick", width=.32, tolerance=.02,
                       points=[point(.46, .22), point(.46, .78)])
        result = process(source, mode="manual", strokes=[guide])
        for xy, color in (((43, 29), top), ((42, 65), bottom)):
            self.assertEqual(result.getpixel(xy), color)
        for xy in ((54, 26), (56, 60), (5, 60), (46, 62)):
            self.assertEqual(result.getpixel(xy)[3], 0)
        # A subtractive stroke on its own starts from the original alpha.
        removed = process(source, mode="manual", strokes=[dict(guide, erase=True)])
        self.assertEqual(removed.getpixel((5, 60)), bottom)
        self.assertEqual(removed.getpixel((42, 65))[3], 0)
        self.assertEqual(removed.getpixel((56, 60)), bottom)
        # A separate path, additive selection and subtractive click coexist.
        removed = process(source, mode="manual", regions=[rect("keep", .05, .05, .15, .15)],
                          strokes=[guide, stroke(.45, .64, .05, tool="quick", erase=True)])
        self.assertEqual(removed.getpixel((45, 64))[3], 0)
        self.assertEqual(removed.getpixel((10, 10)), top)
        self.assertEqual(removed.getpixel((40, 62)), bottom)
        self.assertEqual(removed.getpixel((70, 70))[3], 0)

    def test_quick_edits_an_existing_automatic_matte_and_applies_opacity_once(self):
        source = Image.new("RGBA", (101, 101), (30, 66, 78, 180))
        source.paste((183, 40, 27, 255), (56, 0, 101, 101))
        matte = Image.new("RGBA", source.size)
        matte.paste(source.crop((5, 5, 20, 20)), (5, 5))
        guide = stroke(tool="quick", width=.4, opacity=.5, points=[point(.48, .5)] * 6)
        with patch("portrait.cutout_portrait", return_value=matte):
            result = process(source, mode="portrait", model="local", strokes=[guide])
        self.assertEqual(result.getpixel((7, 10)), matte.getpixel((7, 10)))
        self.assertEqual(result.getpixel((48, 50)), (30, 66, 78, 90))
        self.assertEqual(result.getpixel((59, 50))[3], 0)
        self.assertEqual(result.getpixel((80, 75))[3], 0)
        zero = process(source, mode="manual", strokes=[dict(guide, opacity=0)])
        self.assertEqual(zero.tobytes(), source.tobytes())


class FineEdgeTest(unittest.TestCase):
    def test_uses_high_contrast_channel_to_restore_faint_fibers_and_clear_gaps(self):
        # Red and blue have no usable edge contrast. Only green separates
        # this foreground from its original background.
        bg = np.array([90, 210, 132])
        fg = np.array([90, 30, 132])
        true_alpha = np.zeros((101, 101), np.float32)
        true_alpha[:, :50] = 1
        true_alpha[44, 45:73] = 0.65
        true_alpha[47, 49:75] = 0.25
        true_alpha[53, 43:57] = 0
        rgb = np.rint(bg + true_alpha[:, :, None] * (fg - bg)).astype(np.uint8)
        source = Image.fromarray(rgb).convert("RGBA")
        base = Image.new("RGBA", source.size)
        base.paste(source.crop((0, 0, 50, 101)), (0, 0))
        out = apply_mask_tools(source, base, [], [stroke(0.54, 0.49, 0.52, tool="hair")])
        self.assertEqual(out.getpixel((54, 44)), (90, 30, 132, 166))
        self.assertEqual(out.getpixel((56, 47)), (90, 30, 132, 64))
        self.assertEqual(out.getpixel((47, 53))[3], 0)
        self.assertEqual(out.getpixel((10, 72)), base.getpixel((10, 72)))
        for x, y in ((54, 44), (56, 47), (47, 53)):
            pixel = np.array(out.getpixel((x, y)))
            observed = np.rint(bg + (pixel[:3] - bg) * (pixel[3] / 255)).astype(int)
            np.testing.assert_allclose(observed, rgb[y, x], atol=1)

    def test_unreliable_reference_leaves_matte_untouched(self):
        photo = Image.new("RGBA", (80, 80), (87, 132, 91, 255))
        prior = Image.new("RGBA", photo.size, (71, 45, 156, 0))
        prior.paste(photo.crop((0, 0, 40, 80)), (0, 0))
        out = apply_mask_tools(photo, prior, [], [stroke(tool="hair")])
        self.assertEqual(out.tobytes(), prior.tobytes())
        out = process(photo, mode="manual", strokes=[stroke(tool="hair")])
        self.assertEqual(out.tobytes(), photo.tobytes())

    def test_colored_local_glow_and_material_can_coexist_with_portrait(self):
        bg = (10, 28, 51)
        source = Image.new("RGBA", (120, 100), (*bg, 255))
        base = Image.new("RGBA", source.size)
        base.paste((135, 31, 45, 255), (54, 20, 65, 90))
        source.paste((135, 31, 45, 255), (54, 20, 65, 90))
        source.putpixel((28, 43), (10, 28, 71, 255))
        source.putpixel((80, 52), (221, 227, 242, 255))
        regions = [rect("glow", 0.12, 0.3, 0.37, 0.6), rect("material", 0.60, 0.3, 0.80, 0.7)]
        with patch("portrait.cutout_portrait", return_value=base):
            result = process(source, mode="portrait", regions=regions, model="local")
        self.assertEqual(result.getpixel((60, 63)), base.getpixel((60, 63)))
        self.assertEqual(result.getpixel((26, 48))[3], 0)
        self.assertEqual(result.getpixel((28, 43)), (10, 28, 255, 25))
        self.assertGreater(result.getpixel((80, 52))[3], 220)
        manual = process(source, mode="manual", regions=[regions[0]])
        self.assertEqual(result.getpixel((28, 43)), manual.getpixel((28, 43)))
        self.assertEqual(manual.getpixel((26, 48))[3], 0)

    def test_local_lights_reject_near_black_noise_and_retain_clean_dim_falloff(self):
        rng = np.random.default_rng(58)
        dark = rng.integers(4, 7, (100, 100, 3), dtype=np.uint8)
        dark[49:52, 45:55, :] = (0, 5, 43)
        region = rect("glow", 0.3, 0.3, 0.7, 0.7)
        for pixels in (dark, 255 - dark):
            out = process(Image.fromarray(pixels), mode="manual", regions=[region])
            color = out.getpixel((50, 50))
            self.assertTrue(34 <= color[3] <= 44, color)
            self.assertLessEqual(out.getpixel((46, 46))[3], 2)
        photo = Image.new("RGBA", (100, 100), (0, 0, 0, 255))
        photo.putpixel((50, 50), (0, 0, 3, 255))
        out = process(photo, mode="manual", regions=[region])
        self.assertEqual(out.getpixel((50, 50)), (0, 0, 255, 3))

    def test_glow_preserves_supplied_straight_rgba(self):
        photo = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        photo.putpixel((50, 50), (84, 206, 234, 74))
        out = apply_mask_tools(photo, Image.new("RGBA", photo.size), [rect("glow", 0.3, 0.3, 0.7, 0.7)], [])
        self.assertEqual(out.getpixel((50, 50)), photo.getpixel((50, 50)))
