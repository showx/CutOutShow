import io
import json
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from glow_cli import read_source_image
from image_limits import MAX_OUTPUT_PIXELS, MAX_SOURCE_PIXELS, configure_image_limits, get_image_limits
from sam_composite import compose_request
from upscale import RealEsrganUpscaler, output_size


class ImageLimitsTests(unittest.TestCase):
    def setUp(self):
        previous = get_image_limits()
        self.addCleanup(configure_image_limits, previous.max_source_pixels, previous.max_output_pixels)

    def test_invalid_settings_leave_both_previous_limits_intact(self):
        configure_image_limits(50, 100)
        previous = get_image_limits()
        for source, output in ((0, 100), (MAX_SOURCE_PIXELS + 1, 100), (8, True),
                               (8, 1.5), (8, MAX_OUTPUT_PIXELS + 1)):
            with self.subTest(source=source, output=output), self.assertRaises(ValueError):
                configure_image_limits(source, output)
            self.assertEqual(get_image_limits(), previous)

    def test_source_limit_checked_before_pixel_decode(self):
        configure_image_limits(40, 1000)
        stream = io.BytesIO()
        Image.new("RGB", (8, 5)).save(stream, "PNG")
        self.assertEqual(read_source_image(stream).size, (8, 5))
        configure_image_limits(39, 1000)
        with patch("PIL.PngImagePlugin.PngImageFile.load", side_effect=AssertionError("decoded")), \
                self.assertRaisesRegex(ValueError, "39"):
            read_source_image(stream)

    def test_upright_and_rotated_uploads_produce_independent_rgba_images(self):
        for angle, size in ((1, (2, 3)), (6, (3, 2))):
            with self.subTest(orientation=angle), io.BytesIO() as stream:
                original = Image.new("RGBA", (2, 3), (25, 47, 89, 15))
                original.putpixel((1, 0), (1, 2, 3, 4))
                orientation = Image.Exif()
                orientation[274] = angle
                original.save(stream, "PNG", exif=orientation)
                result = read_source_image(stream)
            self.assertEqual((result.mode, result.size), ("RGBA", size))
            self.assertEqual(result.getpixel((2, 1) if angle == 6 else (1, 0)), (1, 2, 3, 4))

    def test_sam_composition_checks_cached_source_before_reading_mask(self):
        configure_image_limits(40, 1000)
        source = Image.new("RGBA", (9, 5))
        header = {"id": "cached", "base": "source", "action": "remove",
                  "sourceBytes": 0, "baseBytes": 0, "maskBytes": 1}
        request = io.BytesIO(json.dumps(header).encode() + b"\n" + b"?")
        with self.assertRaisesRegex(ValueError, "40"):
            compose_request(request, len(request.getvalue()), lambda _: source)
        self.assertEqual(request.read(), b"?")

    def test_upscaler_rejects_input_or_output_before_transpose_or_inference(self):
        engine = RealEsrganUpscaler("unused.onnx")
        configure_image_limits(40, 640)
        self.assertEqual(output_size((8, 5), 4), (32, 20))
        with patch("upscale.ImageOps.exif_transpose", side_effect=AssertionError("decoded")):
            with self.assertRaisesRegex(ValueError, "原图不能超过 40"):
                engine.upscale(Mock(size=(9, 5)), 4)
            with self.assertRaisesRegex(ValueError, "放大结果不能超过 640"):
                engine.upscale(Mock(size=(8, 5)), 8)
