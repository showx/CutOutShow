import unittest

import numpy as np
from PIL import Image

from emission import extract_emission


class EmissionTests(unittest.TestCase):
    def test_black_plate_recovers_dim_color_and_preserves_bright_core(self):
        original = Image.new("RGB", (64, 24))
        for x, value in enumerate([1, 8, 51, 128, 202, 255], 20):
            original.paste((0, 0, value), (x, 5, x + 1, 15))
        result = extract_emission(original)
        self.assertEqual(result.getpixel((2, 2)), (0, 0, 0, 0))
        for x, value in enumerate([1, 8, 51, 128, 202, 255], 20):
            self.assertEqual(result.getpixel((x, 8)), (0, 0, 255, value))

    def test_colored_plate_recomposes_and_does_not_keep_the_plate_in_the_light(self):
        bg = (20, 110, 200)
        original = Image.new("RGB", (60, 40), bg)
        original.paste((12, 164, 222), (15, 10, 40, 30))
        result = extract_emission(original)
        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertLess(abs(result.getpixel((25, 15))[3] - 102), 2)
        self.assertLessEqual(result.getpixel((25, 15))[0], 1)
        recomposed = Image.alpha_composite(Image.new("RGBA", original.size, bg + (255,)), result)
        self.assertLessEqual(np.abs(np.asarray(recomposed.convert("RGB"), dtype=int) - np.asarray(original)).max(), 1)

    def test_existing_transparency_is_preserved_and_busy_background_is_rejected(self):
        existing = Image.new("RGBA", (30, 20))
        existing.putpixel((7, 9), (200, 230, 250, 41))
        self.assertEqual(extract_emission(existing).tobytes(), existing.tobytes())
        busy = Image.new("RGB", (60, 40), "white")
        busy.paste("black", (0, 0, 30, 40))
        with self.assertRaisesRegex(ValueError, "纯色背景"):
            extract_emission(busy)

    def test_near_black_plate_noise_does_not_turn_blue_flame_into_black_specks(self):
        noise = np.random.default_rng(4).integers(1, 9, (80, 120, 3), dtype=np.uint8)
        noise[25:45, 30:70] = (0, 30, 65)
        result = extract_emission(Image.fromarray(noise))
        r, g, b, alpha = result.getpixel((50, 35))
        self.assertLessEqual(r, 2)
        self.assertGreater(b, 245)
        self.assertTrue(50 < alpha < 75)
