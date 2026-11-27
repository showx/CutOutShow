import unittest

import numpy as np
from PIL import Image

from auto_edges import auto_chroma_cutout, refine_auto_edges


class AutomaticEdgesTest(unittest.TestCase):
    def test_connected_chroma_plate_preserves_enclosed_key_color_and_unmixes_edge(self):
        bg, fg = (30, 225, 10, 255), (230, 45, 30, 255)
        source = Image.new("RGBA", (71, 53), bg)
        source.paste(fg, (12, 8, 59, 44))
        source.paste((130, 135, 20, 255), (11, 10, 12, 42))
        source.paste(bg, (31, 19, 36, 25))  # same color, enclosed in the subject
        before = source.tobytes()
        result = auto_chroma_cutout(source)
        self.assertEqual(result.getpixel((0, 0)), (0, 0, 0, 0))
        self.assertEqual(result.getpixel((34, 22)), bg)
        self.assertEqual(result.getpixel((18, 16)), fg)
        self.assertEqual(result.getpixel((11, 26)), (*fg[:3], 128))
        self.assertEqual(source.tobytes(), before)

    def test_nonuniform_background_and_preexisting_alpha_do_not_trigger_keying(self):
        source = Image.new("RGBA", (53, 71), (42, 211, 15, 255))
        self.assertIsNone(auto_chroma_cutout(source))
        source.paste((120, 50, 250, 255), (7, 24, 29, 41))
        source.putpixel((0, 10), (42, 211, 15, 128))
        self.assertIsNone(auto_chroma_cutout(source))
        source.paste((232, 48, 157, 255), (0, 0, 53, 26))
        self.assertIsNone(auto_chroma_cutout(source))
        self.assertIsNone(auto_chroma_cutout(Image.new("RGBA", (1, 1))))

    def test_textured_backdrop_is_cleaned_without_weakening_fine_hair_and_objects(self):
        rng = np.random.default_rng(8921)
        rgb = np.repeat(rng.integers(135, 175, (112, 128, 1), dtype=np.uint8), 3, axis=2)
        rgb[:, 67:115] = (67, 38, 28)
        alpha = np.zeros((112, 128), dtype=np.uint8)
        alpha[:, 67:115] = 255
        alpha[43:77:2, 52:64:2] = 44  # matte leaks into rough, repeating backing
        rgb[23, 34:67] = (65, 37, 28)
        alpha[23, 34:67] = 170  # a long, genuine fine strand
        rgb[82:86, 49:52] = (230, 211, 39)
        alpha[82:86, 49:52] = 255  # a truly detached accessory
        source = Image.fromarray(rgb).convert("RGBA")
        base = source.copy()
        base.putalpha(Image.fromarray(alpha))
        result = np.asarray(refine_auto_edges(source, base))
        self.assertLess(np.mean(result[43:77:2,52:64:2,3]), 21)
        self.assertTrue(np.all(result[:, 67:115, 3] == 255))
        self.assertTrue(np.all(result[23, 39:62, 3] >= 170))
        self.assertTrue(np.all(result[82:86, 49:52, 3] == 255))
        self.assertTrue(np.all(result[2:10, 2:33, 3] == 0))

    def test_quiet_plate_restores_an_underestimated_fine_edge(self):
        source = Image.new("RGBA", (93, 89), (200, 200, 200, 255))
        source.paste((40, 40, 40, 255), (48, 0, 93, 89))
        source.paste((120, 120, 120, 255), (47, 0, 48, 89))
        base = Image.new("RGBA", source.size)
        base.paste((40, 40, 40, 255), (48, 0, 93, 89))
        base.paste((40, 40, 40, 78), (47, 0, 48, 89))
        result = refine_auto_edges(source, base)
        self.assertTrue(85 < result.getpixel((47, 43))[3] < 128)
        self.assertEqual(result.getpixel((50, 43)), base.getpixel((50, 43)))

    def test_existing_transparent_art_is_unchanged_at_every_pixel(self):
        data = np.random.default_rng(202).integers(0, 256, (45, 53, 4), dtype=np.uint8)
        source = Image.fromarray(data)
        self.assertEqual(refine_auto_edges(source, source).tobytes(), source.tobytes())
