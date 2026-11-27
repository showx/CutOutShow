import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw

from modnet import ModNet, _cutout_pixels, _input_size


class ModNetTest(unittest.TestCase):
    def test_model_shape_and_size_limits(self):
        self.assertEqual(_input_size((1440, 2560)), (512, 896))
        self.assertEqual(_input_size((309, 721)), (288, 704))
        self.assertEqual(_input_size((8192, 1)), (1536, 32))
        self.assertEqual(_input_size((1, 1)), (512, 512))

    def test_existing_alpha_and_straight_color_survive(self):
        source = Image.new("RGBA", (8, 5), (40, 120, 86, 99))
        source.putpixel((1, 2), (140, 12, 88, 0))
        matte = Image.new("L", source.size, 200)
        matte.putpixel((3, 2), 55)
        cut = _cutout_pixels(source, source.convert("RGB"), matte)
        self.assertEqual(cut.getpixel((7, 1)), (40, 120, 86, 99))
        self.assertEqual(cut.getpixel((3, 2)), (40, 120, 86, 55))
        self.assertEqual(cut.getpixel((1, 2)), (0, 0, 0, 0))

    def test_soft_edge_loses_photographed_background_color(self):
        source = Image.new("RGBA", (128, 128), (255, 255, 255, 255))
        source.paste((160, 21, 45, 255), (64, 0, 128, 128))
        source.paste((208, 138, 150, 255), (63, 0, 64, 128))
        matte = Image.new("L", source.size)
        ImageDraw.Draw(matte).rectangle((64, 0, 127, 127), fill=255)
        matte.paste(128, (63, 0, 64, 128))
        cut = _cutout_pixels(source, source.convert("RGB"), matte)
        edge = cut.getpixel((63, 55))
        self.assertEqual(edge[3], 128)
        for actual, expected in zip(edge[:3], (160, 21, 45)):
            self.assertLess(abs(actual-expected), 3)
        self.assertEqual(cut.getpixel((100, 41)), source.getpixel((100, 41)))

    @patch("onnxruntime.InferenceSession")
    def test_reuses_session_and_honors_exif_and_original_dimensions(self, make_session):
        source = Image.new("RGB", (640, 200), (255, 0, 0))
        source.getexif()[274] = 6
        model = ModNet("unused.onnx")
        net = make_session.return_value
        net.get_inputs.return_value = [Mock(name="input")]
        net.get_inputs.return_value[0].name = "input"

        def run(_, inputs):
            tensor = inputs["input"]
            self.assertEqual(tensor.shape, (1, 3, 640, 192))
            np.testing.assert_allclose(tensor[0, :, 0, 0], [1, -1, -1])
            return [np.ones((1, 1, 640, 192), np.float32)]

        net.run.side_effect = run
        for _ in range(2):
            image = model.cutout(source)
            self.assertEqual(image.size, (200, 640))
            self.assertEqual(image.mode, "RGBA")
            self.assertEqual(image.getpixel((30, 60)), (255, 0, 0, 255))
        make_session.assert_called_once()

    def test_empty_image_skips_model(self):
        self.assertIsNone(ModNet("invalid").cutout(Image.new("RGBA", (50, 30))).getbbox())
