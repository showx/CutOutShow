import unittest

import numpy as np
from PIL import Image, ImageDraw

from material import refine_material_regions, validate_material_regions


def rectangle(strength=1):
    return {"points": [{"x": x, "y": y} for x, y in
                       [(0.25, 0.2), (0.75, 0.2), (0.75, 0.8), (0.25, 0.8)]], "strength": strength}


class MaterialRegionsTest(unittest.TestCase):
    def setUp(self):
        self.source = Image.new("RGBA", (120, 100), (120, 123, 129, 255))
        self.base = Image.new("RGBA", self.source.size, (22, 18, 27, 0))
        self.base.paste(self.source.crop((40, 38, 82, 76)), (40, 38))
        ImageDraw.Draw(self.source).line([(40, 32), (78, 32)], fill=(249, 217, 135, 255), width=2)

    def test_rebuilds_lost_rim_and_opens_gray_interior_only_inside_selection(self):
        result = refine_material_regions(self.source, self.base, [rectangle()])
        self.assertGreater(result.getpixel((60, 32))[3], 240)
        self.assertEqual(result.getpixel((56, 58))[3], 0)
        old = np.asarray(self.base)
        new = np.asarray(result)
        outside = np.ones((100, 120), dtype=bool)
        outside[20:80, 30:90] = False
        np.testing.assert_array_equal(new[outside], old[outside])

    def test_strength_blends_premultiplied_and_overlaps_do_not_stack(self):
        half = refine_material_regions(self.source, self.base, [rectangle(0.5)])
        self.assertIn(half.getpixel((56, 58))[3], (127, 128))
        self.assertEqual(half.getpixel((56, 58))[:3], (120, 123, 129))
        full = refine_material_regions(self.source, self.base, [rectangle()])
        self.assertEqual(half.getpixel((60, 32))[:3], full.getpixel((60, 32))[:3])
        for strengths in [(0.5, 1), (1, 0.5), (1, 1)]:
            merged = refine_material_regions(self.source, self.base, [rectangle(v) for v in strengths])
            self.assertEqual(merged.tobytes(), full.tobytes())
        self.assertIs(refine_material_regions(self.source, self.base, [rectangle(0)]), self.base)
        self.assertIs(refine_material_regions(self.source, self.base, None), self.base)

    def test_fallback_on_complex_or_missing_backdrop(self):
        texture = np.random.default_rng(5).integers(0, 256, (100, 120, 3), dtype=np.uint8)
        isolated = self.base.copy()
        for source in (isolated, Image.fromarray(texture).convert("RGBA")):
            with self.subTest():
                out = refine_material_regions(source, self.base, [rectangle()])
                self.assertEqual(out.getpixel((56, 58)), (120, 123, 129, 128))
                self.assertEqual(out.getpixel((60, 32))[3], 0)

    def test_translucent_source_limits_reconstructed_coverage(self):
        self.source.putpixel((61, 32), (250, 220, 135, 79))
        self.source.putpixel((62, 32), (245, 12, 15, 0))
        out = refine_material_regions(self.source, self.base, [rectangle()])
        self.assertGreater(out.getpixel((61, 32))[3], 0)
        self.assertLessEqual(out.getpixel((61, 32))[3], 79)
        self.assertEqual(out.getpixel((62, 32))[3], 0)

    def test_invalid_geometry_and_sizes(self):
        points = rectangle()["points"]
        for regions in (None, [], (), [rectangle(), {"points": points}]):
            validate_material_regions(regions)
        for regions in ([{"points": points[:2]}], [{"points": [points[0]] * 3}],
                        [{"points": [{"x": x, "y": x} for x in (0, 0.5, 1)]}],
                        [{"points": points + [{"x": 2, "y": 0}]}], [{"points": points * 129}],
                        [rectangle()] * 17, [{"points": points * 128}] * 9,
                        [rectangle(-0.2)], [rectangle(float("nan"))], [rectangle(True)],
                        [rectangle("0.5")]):
            with self.subTest(), self.assertRaises(ValueError):
                validate_material_regions(regions)
