from pathlib import Path
import math
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import seal_alternate as alternate
import seal_renderer as renderer


class AlternateSealTests(unittest.TestCase):
    def test_scan_mask_removes_both_baked_name_and_number(self):
        scan = Image.new("RGB", (459, 459), "white")
        ink = (233, 80, 90)
        draw = ImageDraw.Draw(scan)
        draw.ellipse((29, 29, 429, 429), outline=ink, width=11)
        star = []
        for i in range(10):
            radius = 62 if i % 2 == 0 else 24
            angle = i * math.pi / 5
            star.append((229 + radius * math.sin(angle), 229 - radius * math.cos(angle)))
        draw.polygon(star, fill=ink)
        clean = alternate.clean_face(scan)
        draw.rectangle((111, 96, 331, 126), fill=ink)
        draw.text((180, 390), "3300000001234", fill=ink)
        self.assertEqual(alternate.clean_face(scan).tobytes(), clean.tobytes())
        self.assertTrue(clean.getchannel("A").getpixel((200, 200)))
        self.assertEqual(clean.getpixel((200, 95)), (0, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "尺寸"):
            alternate.clean_face(scan.resize((300, 300)))

    def test_alternate_path_is_optional_and_can_be_overridden(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new.psd"
            with patch.dict(os.environ, STAMP_ALTERNATE_PSD_PATH=str(path)):
                self.assertFalse(alternate.alternate_available())
                path.touch()
                self.assertTrue(alternate.alternate_available())

    def test_multiply_copy_matches_photoshop_transfer_on_white(self):
        colors = Image.new("RGB", (2, 1), "white")
        colors.putpixel((1, 0), (240, 123, 131))
        ink = alternate._overprint(colors, .4)
        white = Image.new("RGBA", ink.size, "white")
        white.alpha_composite(ink)
        result = np.asarray(white)[0, 1, :3]
        rgb = np.array([240, 123, 131]) / 255
        np.testing.assert_allclose(result, 255 * rgb * (.6 + .4 * rgb), atol=1)
        self.assertEqual(ink.getpixel((0, 0)), (0, 0, 0, 0))

    def test_sampled_ink_transfers_grain_without_source_shapes(self):
        paint = Image.new("RGBA", (56, 56), (234, 104, 132, 255))
        draw = ImageDraw.Draw(paint)
        draw.rectangle((30, 0, 55, 55), fill="white")
        draw.rectangle((6, 6, 8, 8), fill=(246, 190, 201, 253))
        sampled = alternate._sample_ink(paint, .4, 11)
        self.assertEqual(sampled.size, (800, 800))
        alpha = np.asarray(sampled)[:, :, 3]
        self.assertGreater(alpha.min(), 0)
        self.assertGreater(np.ptp(alpha), 20)
        self.assertEqual(sampled.tobytes(), alternate._sample_ink(paint, .4, 11).tobytes())

    def test_custom_face_uses_user_text_and_optional_number(self):
        name_arc = renderer.Layout(16, 5.8, 75, 22, .60)
        digits_arc = renderer.Layout(13, 1.07, 87, 10, 1, math.pi, 7)
        ink = Image.new("RGBA", (800, 800), (235, 40, 50, 190))
        digits = Image.new("RGBA", (800, 800), (237, 0, 11, 254))
        template = alternate.AlternateTemplate("example", b"", (name_arc,), digits_arc, ink, digits, ink)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clean.png"
            base = Image.new("RGBA", (200, 200))
            ImageDraw.Draw(base).ellipse((85, 85, 115, 115), fill=(230, 24, 35, 220))
            base.save(path)
            with (patch.object(alternate, "_template", return_value=template),
                  patch.object(alternate, "_prepare", return_value=path),
                  patch.object(renderer, "chinese_font",
                               side_effect=lambda size, face, source_name: ImageFont.load_default(size=size))):
                name = "COMPANY"
                plain = alternate.render_alternate(name)
                short = alternate.render_alternate(name, serial="1")
                numbered = alternate.render_alternate(name, serial="0001")
                chosen = alternate.render_alternate(name, serial="0001", effect="distressed")
                self.assertEqual(numbered.tobytes(), chosen.tobytes())
                np.testing.assert_array_equal(np.asarray(plain)[:500], np.asarray(numbered)[:500])
                self.assertNotEqual(short.tobytes(), numbered.tobytes())
                self.assertNotEqual(plain.tobytes(), alternate.render_alternate("ANOTHER").tobytes())
                with self.assertRaisesRegex(ValueError, "编号"):
                    alternate.render_alternate(name, serial="００１")
                with patch.object(alternate, "_draw_characters", wraps=renderer._draw_characters) as draw:
                    alternate.render_alternate("X" * 48, serial="0" * 18)
                    chosen = draw.call_args.args[-1]
                    self.assertLess(chosen.span + digits_arc.span, math.tau - .15)
