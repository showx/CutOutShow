import unittest
from unittest.mock import patch

from PIL import Image

from general_subject import apply_subject_mask, cutout_subject


class GeneralSubjectTests(unittest.TestCase):
    def test_preserves_soft_coverage_and_cleans_background_spill(self):
        image = Image.new("RGBA", (18, 16), "white")
        mask = Image.new("L", image.size)
        examples = [
            ((40, 30, 50, 255), 80, (40, 30, 50, 80)),
            ((20, 30, 40, 255), 255, (20, 30, 40, 255)),
            ((250, 250, 250, 255), 40, (223, 223, 223, 40)),
            ((100, 42, 230, 128), 200, (100, 42, 230, 100)),
            ((100, 42, 230, 0), 255, (0, 0, 0, 0)),
        ]
        for x, (source, coverage, _) in enumerate(examples):
            image.putpixel((x, 0), source)
            mask.putpixel((x, 0), coverage)
        result = apply_subject_mask(image, mask)
        for x, (_, _, expected) in enumerate(examples):
            self.assertEqual(result.getpixel((x, 0)), expected)
        self.assertEqual(result.getpixel((12, 12)), (0, 0, 0, 0))
        with self.assertRaises(ValueError):
            apply_subject_mask(image, Image.new("L", (2, 2)))

    def test_uses_photo_orientation_for_mask_and_export(self):
        image = Image.new("RGB", (9, 3), (150, 120, 90))
        image.getexif()[274] = 6
        with patch("cutout.open_subject_session") as session, patch("cutout.mask_from_image") as predict:
            predict.return_value = Image.new("L", (3, 9), 255)
            result = cutout_subject(image, "subject.onnx")
        session.assert_called_once_with("subject.onnx")
        self.assertEqual(predict.call_args.args[1].size, (3, 9))
        self.assertEqual(result.size, (3, 9))
        self.assertEqual(result.getpixel((0, 0)), (150, 120, 90, 255))


if __name__ == "__main__":
    unittest.main()
