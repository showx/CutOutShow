import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFilter

from portrait import _apply_matte, _model_input, cutout_portrait


class PortraitCutoutTest(unittest.TestCase):
    def test_damaged_rgba_recovers_opaque_person_against_old_backdrop(self):
        source = Image.new("RGBA", (64, 80), (255, 255, 255, 27))
        mask = Image.new("L", source.size)
        ImageDraw.Draw(mask).rectangle((18, 10, 47, 70), fill=255)
        source.paste((255, 150, 99, 105), (18, 10, 48, 71))
        source.putpixel((22, 25), (200, 1, 30, 0))
        photo = _model_input(source)
        self.assertEqual(photo.getpixel((22, 25)), (255, 255, 255))
        result = _apply_matte(source, photo, mask)
        self.assertEqual(result.getpixel((5, 5)), (0, 0, 0, 0))
        self.assertEqual(result.getpixel((22, 25)), (0, 0, 0, 0))
        self.assertEqual(result.getpixel((27, 45)), photo.getpixel((27, 45)) + (255,))

    def test_existing_valid_translucency_survives_confident_prediction(self):
        source = Image.new("RGBA", (30, 40))
        mask = Image.new("L", source.size)
        ImageDraw.Draw(mask).rectangle((5, 5, 24, 34), fill=255)
        source.paste((160, 70, 60, 255), (5, 5, 25, 35))
        source.paste((40, 60, 110, 132), (8, 9, 22, 30))
        result = _apply_matte(source, _model_input(source), mask)
        self.assertEqual(result.getpixel((10, 16)), (40, 60, 110, 132))
        self.assertEqual(result.getpixel((0, 0)), (0, 0, 0, 0))

    def test_colored_edge_loses_previous_white_spill(self):
        source = Image.new("RGBA", (60, 40), (255, 255, 255, 255))
        mask = Image.new("L", source.size)
        source.paste((20, 80, 160, 255), (20, 6, 40, 34))
        source.paste((138, 168, 208, 255), (19, 6, 20, 34))
        mask.paste(255, (20, 6, 40, 34))
        mask.paste(128, (19, 6, 20, 34))
        result = _apply_matte(source, _model_input(source), mask)
        edge = result.getpixel((19, 20))
        for actual, expected in zip(edge, (20, 80, 160, 128)):
            self.assertLessEqual(abs(actual - expected), 6)
        self.assertEqual(result.getpixel((20, 20)), (20, 80, 160, 255))

    def test_brushes_can_restore_and_remove_opaque_pixels(self):
        source = Image.new("RGBA", (30, 40), (190, 40, 60, 255))
        mask = Image.new("L", source.size)
        keep = Image.new("L", source.size)
        remove = Image.new("L", source.size)
        keep.putpixel((8, 10), 255)
        keep.putpixel((9, 10), 255)
        remove.putpixel((9, 10), 255)
        result = _apply_matte(source, _model_input(source), mask, keep, remove)
        self.assertEqual(result.getpixel((8, 10)), source.getpixel((8, 10)))
        self.assertEqual(result.getpixel((9, 10)), (0, 0, 0, 0))

    def test_offset_edge_can_shrink_background_and_recover_strand(self):
        photo = Image.new("RGBA", (160, 110), "white")
        draw = ImageDraw.Draw(photo)
        draw.rectangle((55, 15, 99, 94), fill=(150, 20, 42))
        draw.rectangle((54, 15, 54, 94), fill=(202, 138, 150))
        draw.line((44, 35, 55, 35), fill=(174, 75, 88))
        mask = Image.new("L", photo.size)
        ImageDraw.Draw(mask).rectangle((51, 15, 99, 94), fill=255)
        prediction = mask.filter(ImageFilter.GaussianBlur(2))
        out = _apply_matte(photo, photo.convert("RGB"), prediction)
        self.assertLess(out.getpixel((51, 40))[3], prediction.getpixel((51, 40)) // 2)
        self.assertGreater(out.getpixel((49, 35))[3], prediction.getpixel((49, 35)) + 80)
        self.assertEqual(out.getpixel((75, 45)), photo.getpixel((75, 45)))

    def test_white_material_outlined_against_white_remains_solid(self):
        photo = Image.new("RGBA", (100, 80), "white")
        draw = ImageDraw.Draw(photo)
        draw.rounded_rectangle((25, 25, 80, 50), radius=9, fill=(253, 251, 249),
                               outline=(105, 64, 32), width=2)
        draw.rectangle((45, 26, 55, 49), fill=(125, 57, 27))
        mask = Image.new("L", photo.size)
        ImageDraw.Draw(mask).rounded_rectangle((25, 25, 80, 50), radius=9, fill=255)
        out = _apply_matte(photo, photo.convert("RGB"), mask.filter(ImageFilter.GaussianBlur(1.5)))
        for point in ((38, 29), (38, 42), (30, 31)):
            self.assertEqual(out.getpixel(point), photo.getpixel(point))

    def test_portrait_requires_model(self):
        with self.assertRaisesRegex(ValueError, "人物抠图需要配置本地模型"):
            cutout_portrait(Image.new("RGB", (10, 10)), None)

    def test_explicit_brushes_win_inside_a_material_region(self):
        photo = Image.new("RGBA", (100, 100), (122, 122, 122, 255))
        mask = Image.new("L", photo.size)
        ImageDraw.Draw(mask).rectangle((30, 30, 70, 70), fill=255)
        ImageDraw.Draw(photo).line((30, 45, 70, 45), fill=(245, 190, 70, 255), width=3)
        region = {"points": [{"x": x, "y": y} for x,y in
                             ((0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8))], "strength": 1}
        keep = Image.new("L", photo.size)
        remove = Image.new("L", photo.size)
        keep.putpixel((50, 54), 255)
        remove.putpixel((50, 45), 255)
        with patch("cutout.subject_guidance", return_value=mask):
            result = cutout_portrait(photo, "local.onnx", keep, remove, [region])
        self.assertEqual(result.getpixel((50, 54)), photo.getpixel((50, 54)))
        self.assertEqual(result.getpixel((50, 45)), (0, 0, 0, 0))
        self.assertLess(result.getpixel((54, 54))[3], 25)
        self.assertGreater(result.getpixel((54, 45))[3], 180)


if __name__ == "__main__":
    unittest.main()
