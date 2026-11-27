import unittest

import numpy as np
from PIL import Image

from auto_recover import recover_attached


class AutoRecoverTest(unittest.TestCase):
    def test_only_wide_color_matched_attachment_is_recovered(self):
        src = Image.new("RGBA", (350, 320), (45, 68, 99, 255))
        base = Image.new("RGBA", src.size)
        cloth = (202, 175, 232, 255)
        src.paste(cloth, (120, 50, 276, 266))
        base.paste(cloth, (120, 50, 276, 266))
        src.paste(cloth, (85, 106, 120, 163))  # broad piece attached to known cloth
        src.paste(cloth, (56, 111, 68, 129))   # disconnected decoration
        src.paste(cloth, (38, 225, 120, 226))  # single narrow color coincidence
        result = recover_attached(src, base)
        self.assertEqual(result.getpixel((98, 133)), cloth)
        self.assertEqual(result.getpixel((62, 120))[3], 0)
        self.assertEqual(result.getpixel((63, 225))[3], 0)
        self.assertEqual(result.crop((124, 50, 266, 265)).tobytes(), base.crop((124, 50, 266, 265)).tobytes())
        self.assertTrue(np.all(np.asarray(result.getchannel("A")) >= np.asarray(base.getchannel("A"))))
        self.assertEqual(base.getpixel((98, 133))[3], 0)

    def test_dominant_mask_or_art_with_existing_alpha_is_untouched(self):
        src = Image.new("RGBA", (145, 112), (93, 108, 175, 255))
        base = Image.new("RGBA", src.size, (123, 142, 165, 255))
        base.paste((0, 0, 0, 0), (4, 4, 30, 32))
        self.assertEqual(recover_attached(src, base).tobytes(), base.tobytes())
        src.putpixel((23, 24), (255, 255, 255, 27))
        self.assertEqual(recover_attached(src, base).tobytes(), base.tobytes())
