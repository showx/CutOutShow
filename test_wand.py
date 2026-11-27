import unittest

from PIL import Image

from wand import refine_wand_edge, wand_mask


class WandTest(unittest.TestCase):
    def test_connected_to_seed_without_wrapping_or_crossing_transparency(self):
        source = Image.new("RGBA", (5, 4), (50, 50, 50, 255))
        source.paste((15, 40, 65, 255), (2, 0, 3, 4))
        source.putpixel((1, 0), (15, 40, 65, 255))
        source.putpixel((0, 1), (50, 50, 50, 0))
        mask = wand_mask(source, {"x": 0, "y": 1}, 0)
        self.assertEqual(mask.getpixel((1, 1)), 255)
        self.assertEqual(mask.getpixel((0, 0)), 0)  # diagonal contact only
        self.assertEqual(mask.getpixel((0, 1)), 0)
        self.assertEqual(mask.getpixel((4, 3)), 0)
        self.assertIsNone(wand_mask(source, {"x": 0, "y": 1 / 3}, 1).getbbox())

    def test_tolerance_relative_to_seed_not_neighbor_and_keeps_source(self):
        source = Image.new("RGBA", (20, 1))
        source.putdata([(10 + i, 50, 60, 255) for i in range(20)])
        before = source.tobytes()
        mask = wand_mask(source, {"x": 1, "y": 1}, 4 / 255)
        self.assertEqual(mask.getbbox(), (15, 0, 20, 1))
        self.assertEqual(source.tobytes(), before)

    def test_chroma_fringe_reconstructs_half_coverage_without_thinning_the_body(self):
        bg, fg = (20, 232, 12, 255), (48, 40, 80, 255)
        source = Image.new("RGBA", (20, 12), bg)
        source.paste(fg, (9, 0, 20, 12))
        source.paste((34, 136, 46, 255), (8, 0, 9, 12))
        source.putpixel((10, 3), bg)  # isolated green decoration
        point = {"x": 0, "y": .5}
        selected = wand_mask(source, point)
        result = source.copy()
        result.putalpha(selected.point(lambda v: 255 - v))
        refine_wand_edge(source, result, selected, {"points": [point]})
        self.assertEqual(result.getpixel((8, 6)), fg[:3] + (128,))
        self.assertEqual(result.getpixel((9, 6)), fg)
        self.assertEqual(result.getpixel((10, 3)), bg)
        self.assertEqual(result.getpixel((2, 6))[3], 0)

    def test_chroma_spill_on_dark_seam_next_to_light_fabric(self):
        source = Image.new("RGBA", (20, 6), (40, 220, 10, 255))
        source.paste((200, 200, 200, 255), (9, 0, 20, 6))
        source.paste((40, 130, 25, 255), (8, 0, 9, 6))
        point = {"x": 0, "y": 0.5}
        selected = wand_mask(source, point)
        result = source.copy()
        result.putalpha(selected.point(lambda v: 255 - v))
        refine_wand_edge(source, result, selected, {"points": [point]})
        self.assertEqual(result.getpixel((8, 3)), (40, 40, 40, 128))
        self.assertEqual(result.getpixel((9, 3)), (200, 200, 200, 255))
