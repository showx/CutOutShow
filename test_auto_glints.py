import unittest

import numpy as np
from PIL import Image

from auto_glints import recover_local_glints


class AutoGlintTest(unittest.TestCase):
    def scene(self, hard=False):
        yy, xx = np.indices((138, 202))
        rgb = np.zeros((138, 202, 3), dtype=np.float32) + (84, 76, 62)
        for x in (84, 163):
            distance = np.hypot(yy - 65, xx - x)
            light = (distance <= 6) if hard else np.exp(-.5 * (distance / 5.4) ** 2)
            rgb += (np.array([253, 250, 245]) - (84, 76, 62)) * light[:, :, None]
        solid = (xx >= 34) & (xx <= 73) & (yy >= 50) & (yy <= 89)
        rgb[solid] = (75, 46, 31)
        source = Image.fromarray(np.uint8(rgb.clip(0, 255))).convert("RGBA")
        base = source.copy()
        base.putalpha(Image.fromarray(np.uint8(solid) * 255))
        return source, base

    def test_recovers_near_edge_halo_but_preserves_subject_and_discards_distant_light(self):
        source, base = self.scene()
        result = recover_local_glints(source, base)
        self.assertGreater(result.getpixel((84, 65))[3], 235)
        self.assertLess(result.getpixel((90, 65))[3], result.getpixel((84, 65))[3])
        self.assertGreater(result.getpixel((90, 65))[3], 60)
        self.assertEqual(result.getpixel((163, 65)), base.getpixel((163, 65)))
        self.assertEqual(result.getpixel((73, 65)), base.getpixel((73, 65)))
        self.assertEqual(base.getpixel((84, 65))[3], 0)

    def test_uniform_hard_disc_and_existing_alpha_are_unchanged(self):
        source, base = self.scene(hard=True)
        self.assertIs(recover_local_glints(source, base), base)
        source, base = self.scene()
        source.putpixel((84, 65), (250, 240, 210, 80))
        self.assertIs(recover_local_glints(source, base), base)
