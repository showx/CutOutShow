import io
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from automatic import _plate_cutout, _review_areas, _small_removals, automatic_cutout
from glow_cli import process_image


class AutomaticTests(unittest.TestCase):
    def test_existing_transparency_is_idempotent_and_manual_edits_win(self):
        image = Image.new("RGBA", (41, 41), (250, 40, 90, 255))
        image.putpixel((0, 0), (66, 77, 88, 0))
        image.putpixel((10, 10), (253, 21, 82, 28))
        report = {}
        self.assertEqual(automatic_cutout(image, report=report).tobytes(), image.tobytes())
        self.assertIn("原图透明度", report["strategy"])
        stream = io.BytesIO()
        image.save(stream, "PNG")
        stroke = dict(width=.12, erase=True, points=[dict(x=.5, y=.5)])
        output = process_image(stream, [stroke], mode="auto")
        self.assertEqual(output.getpixel((20, 20))[3], 0)
        self.assertEqual(output.getpixel((10, 10)), image.getpixel((10, 10)))

    def test_model_free_key_preserves_disconnected_matching_decoration(self):
        image = Image.new("RGBA", (120, 120), (4, 228, 18, 255))
        draw = ImageDraw.Draw(image)
        draw.rectangle((42, 30, 83, 97), fill=(98, 47, 36, 255))
        draw.rectangle((51, 44, 58, 54), fill=(4, 228, 18, 255))
        result = automatic_cutout(image)
        self.assertEqual(result.getpixel((4, 6))[3], 0)
        self.assertEqual(result.getpixel((50, 72)), image.getpixel((50, 72)))
        self.assertEqual(result.getpixel((53, 48)), image.getpixel((53, 48)))

    def test_damaged_transparent_png_requires_independent_subject_confirmation(self):
        image = Image.new("RGBA", (100, 100))
        draw = ImageDraw.Draw(image)
        draw.rectangle((5, 5, 94, 94), fill=(255, 254, 255, 32))
        draw.rectangle((30, 22, 69, 79), fill=(185, 66, 35, 129))
        draw.rectangle((38, 26, 63, 46), fill=(211, 47, 35, 251))
        reference = np.zeros((100, 100), np.float32)
        reference[22:80, 30:70] = 1
        with patch("cutout.subject_guidance", return_value=reference):
            report = {}
            out = automatic_cutout(image, "local.onnx", report=report)
            self.assertIn("白底残留", report["strategy"])
            self.assertEqual(out.getpixel((9, 50))[3], 0)
            self.assertEqual(out.getpixel((49, 60))[3], 255)
        with patch("cutout.subject_guidance", return_value=np.ones_like(reference)):
            self.assertEqual(automatic_cutout(image, "local.onnx").tobytes(), image.tobytes())

    def test_luminous_gradient_exports_soft_saturated_color_on_black(self):
        y, x = np.mgrid[-50:51, -50:51]
        signal = np.rint(235 * np.exp(-(x*x+y*y)/192)).astype(np.uint8)
        rgb = np.stack((signal*0, signal//3, signal), axis=2)
        report = {}
        result = automatic_cutout(Image.fromarray(rgb), report=report)
        self.assertIn("柔光", report["strategy"])
        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertTrue(12 < result.getpixel((65, 50))[3] < 100)
        self.assertGreaterEqual(result.getpixel((65, 50))[2], 250)

    def test_busy_background_requires_local_model_and_studio_texture_is_not_a_glow(self):
        rng = np.random.default_rng(14)
        image = Image.fromarray(rng.integers(0, 255, (78, 116, 3), dtype=np.uint8)).convert("RGBA")
        with self.assertRaisesRegex(ValueError, "复杂背景"):
            automatic_cutout(image)
        studio = Image.new("RGBA", (160, 160), (90, 90, 90))
        draw = ImageDraw.Draw(studio)
        for y in range(96):
            draw.line((44, 30 + y, 118, 30 + y), fill=(60 + y, 70 + y, 80 + y))
        self.assertIsNone(_plate_cutout(studio, studio, (np.array([90, 90, 90]), 7), True))

    def test_uncertain_regions_are_normalized_and_empty_agreement_has_no_targets(self):
        difference = Image.new("L", (240, 400))
        self.assertEqual(_review_areas(difference), [])
        draw = ImageDraw.Draw(difference)
        draw.rectangle((174, 16, 230, 95), fill=235)
        draw.rectangle((14, 288, 65, 360), fill=245)
        areas = _review_areas(difference)
        self.assertGreaterEqual(len(areas), 2)
        for x, y in [(201/240, 49/400), (39/240, 321/400)]:
            self.assertTrue(any(a["x"] <= x <= a["x"]+a["width"] and
                                a["y"] <= y <= a["y"]+a["height"] for a in areas))
        for a in areas:
            self.assertLessEqual(a["x"]+a["width"], 1.000001)
            self.assertLessEqual(a["y"]+a["height"], 1.000001)

    def test_single_view_losing_an_entire_solid_limb_cannot_erase_it(self):
        diff = Image.new("L", (125, 125))
        draw = ImageDraw.Draw(diff)
        draw.rectangle((30, 24, 79, 80), fill=255)
        draw.rectangle((97, 10, 101, 16), fill=255)
        draw.rectangle((0, 55, 6, 62), fill=255)
        permitted = _small_removals(diff, .022)
        self.assertEqual(permitted.getpixel((45, 52)), 0)
        self.assertEqual(permitted.getpixel((99, 12)), 255)
        self.assertEqual(permitted.getpixel((3, 58)), 0)

    def test_one_shared_local_session_produces_the_reported_conflict(self):
        image = Image.new("RGBA", (120, 180), "navy")
        draw = ImageDraw.Draw(image)
        draw.rectangle((34, 24, 95, 157), fill="white")
        calls = []

        def prediction(session, view, path):
            self.assertEqual(session, "cpu")
            w, h = view.size
            pred = np.zeros((h, w), dtype=np.float32)
            pred[h//6:int(h*.87), w//4:(int(w*.88) if not calls else int(w*.62))] = 1
            calls.append(view.size)
            return pred

        from automatic import _predict_subject
        with patch("cutout.open_subject_session", return_value="cpu") as load, patch("cutout.forward_mask", side_effect=prediction):
            report = {}
            matte, conflict = _predict_subject(image, "local.onnx", report)
        load.assert_called_once()
        self.assertEqual(len(calls), 3)
        self.assertGreater(conflict, .25)
        self.assertTrue(report["review"])
        self.assertTrue(report["areas"])
        self.assertEqual(matte.size, image.size)
