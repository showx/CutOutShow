import unittest

import numpy as np
from PIL import Image

from auto_material import refine_auto_material


class AutoMaterialTest(unittest.TestCase):
    def scene(self):
        y, x = np.mgrid[:144, :220]
        plate = np.uint8(np.stack([88 + x / 24, 97 + y / 28, 103 + x / 36], axis=2))
        source = plate.copy()
        veil = (x >= 18) & (x < 123) & (y >= 66) & (y < 85)
        alpha = .06 + .52 * ((1 + np.sin(x * .25 + y * .34)) / 2) ** 2
        source[veil] = np.rint(plate[veil] + alpha[veil, None] * (235 - plate[veil]))
        solid = (x >= 123) & (x < 178) & (y >= 32) & (y < 115)
        source[solid] = (221, 170, 141)
        source[solid & (y > 75)] = (47, 39, 35)
        source[solid & (y > 96)] = (241, 238, 235)
        flat = (x > 22) & (x < 71) & (y > 12) & (y < 42)
        source[flat] = (109, 115, 119)
        original = Image.fromarray(source).convert("RGBA")
        base = original.copy()
        base.putalpha(Image.fromarray((solid | veil | flat).astype(np.uint8) * 255))
        return original, base, plate, veil, solid | flat, alpha

    def test_opens_fold_and_preserves_opaque_items_and_original_color_on_the_measured_plate(self):
        source, base, plate, veil, protected, truth = self.scene()
        result = refine_auto_material(source, base)
        pixels = np.asarray(result).astype(float)
        coverage = pixels[:, :, 3] / 255
        self.assertLess(np.mean(coverage[veil & (truth < .13)]), .58)
        self.assertGreater(np.mean(coverage[veil & (truth > .48)]), .50)
        np.testing.assert_array_equal(pixels[protected], np.asarray(base)[protected])
        self.assertTrue(np.all(coverage[~(protected | veil)] == 0))
        recomposed = pixels[:, :, :3] * coverage[:, :, None] + plate * (1 - coverage[:, :, None])
        self.assertLess(np.mean(abs(recomposed[veil] - np.asarray(source)[veil, :3])), 1.5)

    def test_busy_background_and_preexisting_transparency_pass_through(self):
        original, base, _, veil, protected, _ = self.scene()
        noisy = np.array(original)
        outside = ~(veil | protected)
        noisy[outside, :3] = np.random.default_rng(7).integers(0, 256, (outside.sum(), 3))
        self.assertIs(refine_auto_material(Image.fromarray(noisy), base), base)
        original.putpixel((20, 70), (201, 155, 110, 90))
        self.assertIs(refine_auto_material(original, base), base)

    def test_same_color_hard_outline_is_insufficient_evidence(self):
        original, base, plate, veil, _, _ = self.scene()
        pixels = np.array(original)
        pixels[veil, :3] = plate[veil] + 17
        source = Image.fromarray(pixels)
        new_base = source.copy()
        new_base.putalpha(base.getchannel("A"))
        self.assertIs(refine_auto_material(source, new_base), new_base)

    def test_high_frequency_reflections_on_metal_do_not_seed_automatic_transparency(self):
        original, base, plate, veil, _, _ = self.scene()
        y, x = np.indices(veil.shape)
        levels = np.array([10, 39, 74, 128], dtype=np.uint8)[(x + y) % 4]
        pixels = np.array(original)
        pixels[veil, :3] = plate[veil] + levels[veil, None]
        source = Image.fromarray(pixels)
        new_base = source.copy()
        new_base.putalpha(base.getchannel("A"))
        self.assertIs(refine_auto_material(source, new_base), new_base)
