import unittest

import numpy as np
from PIL import Image, ImageDraw

from glow import cutout_glow


class GlowCutoutTest(unittest.TestCase):
    def test_recovers_glow_and_detached_particle_without_a_model(self):
        source = Image.new("RGB", (50, 24))
        for x, blue in enumerate((16, 32, 64, 128, 255), 20):
            source.putpixel((x, 12), (0, 0, blue))
        source.putpixel((10, 5), (0, 0, 20))
        output = cutout_glow(source)
        self.assertEqual(output.getpixel((2, 2)), (0, 0, 0, 0))
        self.assertEqual(output.getpixel((10, 5)), (0, 0, 255, 20))
        for x, blue in enumerate((16, 32, 64, 128, 255), 20):
            self.assertEqual(output.getpixel((x, 12)), (0, 0, 255, blue))

    def test_compact_dark_detail_is_protected(self):
        source = Image.new("RGB", (40, 30))
        draw = ImageDraw.Draw(source)
        draw.rectangle((10, 10, 29, 20), fill=(100, 160, 230))
        draw.rectangle((15, 12, 17, 14), fill=(0, 0, 0))
        self.assertEqual(cutout_glow(source).getpixel((16, 13)), (0, 0, 0, 255))

    def test_solid_dark_body_inside_bright_contour_stays_opaque(self):
        source = Image.new("RGB", (230, 150), (8, 10, 17))
        draw = ImageDraw.Draw(source)
        draw.polygon([(15, 25), (210, 125), (40, 102), (62, 65)],
                     fill=(24, 55, 77), outline=(99, 207, 255), width=5)
        draw.polygon([(55, 51), (167, 107), (82, 76)], fill=(3, 7, 16))
        output = cutout_glow(source)
        self.assertEqual(output.getpixel((83, 90)), (24, 55, 77, 255))
        self.assertEqual(output.getpixel((96, 77)), source.getpixel((96, 77)) + (255,))

    def test_a_dim_blue_halo_has_no_black_rim_on_white(self):
        source = Image.new("RGB", (30, 30), (5, 5, 4))
        source.putpixel((16, 14), (2, 5, 16))
        alpha = cutout_glow(source).getpixel((16, 14))[3]
        self.assertTrue(10 <= alpha <= 14)

    def test_model_guidance_is_stronger_on_textured_material_than_soft_light(self):
        source = Image.new("RGB", (100, 60), (5, 5, 5))
        draw = ImageDraw.Draw(source)
        for x in range(20, 42, 2):
            draw.line((x, 12, x, 48), fill=(12, 28, 59))
        draw.rectangle((60, 12, 80, 48), fill=(12, 28, 59))
        # A smooth transition avoids a hard contour around the glow.
        for x in range(58, 83):
            for y in range(10, 52):
                blend = min(1, max(0, min(x - 58, 82 - x, y - 10, 51 - y) / 5))
                source.putpixel((x, y), tuple(round(5 + blend * v) for v in (7, 23, 54)))
        guide = Image.new("L", source.size)
        ImageDraw.Draw(guide).rectangle((17, 9, 84, 50), fill=185)
        inferred = cutout_glow(source, guide)
        self.assertGreater(inferred.getpixel((28, 30))[3], 110)
        self.assertLess(inferred.getpixel((70, 30))[3], 70)

    def test_recomposes_onto_white_and_colored_backgrounds(self):
        for background in ((255, 255, 255), (30, 190, 70)):
            with self.subTest(background=background):
                source = Image.new("RGB", (60, 30), background)
                pixel = tuple(round((a + b) / 2) for a, b in zip(background, (10, 20, 240)))
                source.putpixel((20, 15), pixel)
                output = cutout_glow(source)
                self.assertEqual(output.getpixel((0, 0))[3], 0)
                self.assertTrue(0 < output.getpixel((20, 15))[3] < 255)
                composite = Image.new("RGBA", source.size, background + (255,))
                composite.alpha_composite(output)
                reconstructed = composite.getpixel((20, 15))[:3]
                self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(pixel, reconstructed)))

    def test_subject_core_and_brushes_preserve_input_alpha(self):
        source = Image.new("RGBA", (40, 30), (0, 0, 0, 255))
        pixels = np.zeros((30, 40), dtype=np.float32)
        pixels[10:22, 8:22] = 1.0
        keep = Image.new("L", source.size)
        remove = Image.new("L", source.size)
        for x in (12, 25, 30):
            source.putpixel((x, 15), (5, 6, 7, 123))
        keep.putpixel((25, 15), 255)
        keep.putpixel((30, 15), 255)
        remove.putpixel((30, 15), 255)
        output = cutout_glow(source, pixels, keep, remove)
        self.assertEqual(output.getpixel((12, 15)), (5, 6, 7, 123))
        self.assertEqual(output.getpixel((25, 15)), (5, 6, 7, 123))
        self.assertEqual(output.getpixel((30, 15)), (0, 0, 0, 0))

    def test_already_cut_out_art_keeps_its_visible_pixels(self):
        source = Image.new("RGBA", (20, 20))
        draw = ImageDraw.Draw(source)
        draw.rectangle((0, 2, 12, 19), fill=(15, 60, 120, 255))
        source.putpixel((14, 5), (90, 20, 222, 10))
        self.assertEqual(cutout_glow(source).tobytes(), source.tobytes())


if __name__ == "__main__":
    unittest.main()
