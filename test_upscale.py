import unittest
from unittest.mock import Mock, call, patch

import numpy as np
from PIL import Image

from upscale import RealEsrganUpscaler, output_size


def repeat_pixels(outputs, inputs):
    tensor = inputs["rgb"]
    return [tensor.repeat(4, axis=2).repeat(4, axis=3)]


class UpscaleTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("onnxruntime.InferenceSession")
        self.make_session = patcher.start()
        self.addCleanup(patcher.stop)
        self.session = self.make_session.return_value
        self.session.get_inputs.return_value = [Mock()]
        self.session.get_inputs.return_value[0].name = "rgb"
        self.session.run.side_effect = repeat_pixels
        self.engine = RealEsrganUpscaler("test.onnx")

    def test_output_budget_and_scale_are_checked_before_decoding(self):
        for scale, size in [(2, (3840, 2160)), (4, (1920, 1080)), (8, (960, 540))]:
            self.assertEqual(output_size(size, scale), (7680, 4320))
        self.assertEqual(output_size((3000, 3000), 2), (6000, 6000))
        self.assertEqual(output_size((1500, 1500), 4), (6000, 6000))
        for scale, size in [(2, (3001, 3000)), (8, (751, 750)), (4, (1501, 1500)), (4, (8193, 1)),
                            (8, (1, 0)), ("4", (1, 1)), (3, (10, 10)), (8.0, (1, 1))]:
            with self.subTest(scale=scale, size=size), self.assertRaises(ValueError):
                self.engine.upscale(Mock(size=size), scale)
        self.make_session.assert_not_called()

    def test_tiled_output_matches_full_frame_including_boundaries(self):
        def convolve(_, inputs):
            tensor = inputs["rgb"]
            self.assertEqual(tensor.dtype, np.float32)
            self.assertTrue(tensor.flags.c_contiguous)
            # This operator observes the previous row and column. Missing tile
            # overlap would replicate a wrong pixel at each internal boundary.
            pad = np.pad(tensor, ((0, 0), (0, 0), (1, 0), (1, 0)), mode="edge")
            return repeat_pixels(None, {"rgb": (pad[:, :, :-1, :-1] + tensor) / 2})

        self.session.run.side_effect = convolve
        raw = np.random.default_rng(42).integers(0, 256, (113, 205, 3), np.uint8)
        source = Image.fromarray(raw)
        actual = self.engine.upscale(source, 4)
        tensor = np.ascontiguousarray(raw.transpose(2, 0, 1)[None], dtype=np.float32) / 255
        expected, = convolve(None, {"rgb": tensor})
        expected = np.rint(expected[0].transpose(1, 2, 0) * 255).astype(np.uint8)
        np.testing.assert_array_equal(np.asarray(actual.convert("RGB")), expected)
        self.assertEqual(actual.getchannel("A").getextrema(), (255, 255))
        self.assertGreater(self.session.run.call_count, 1)
        self.make_session.assert_called_once()
        self.assertEqual(self.make_session.call_args.kwargs["providers"], ["CPUExecutionProvider"])

    def test_two_preserves_lanczos_filter_across_tile_boundaries(self):
        # Independent stripes exercise both seams without depending on Pillow's
        # choice of horizontal-first or vertical-first rounding for narrow tiles.
        raw = np.zeros((113, 205, 3), np.uint8)
        raw[:, ::2, 0] = 255
        raw[::2, :, 1] = 255
        source = Image.fromarray(raw)
        actual = self.engine.upscale(source, 2)
        native = source.resize((source.width * 4, source.height * 4), Image.Resampling.NEAREST)
        expected = native.resize((source.width * 2, source.height * 2), Image.Resampling.LANCZOS)
        np.testing.assert_array_equal(np.asarray(actual.convert("RGB")), np.asarray(expected))

    def test_non_native_scales_use_lanczos_after_one_model_pass_and_preserve_soft_alpha(self):
        raw = np.random.default_rng(5).integers(0, 256, (7, 12, 4), np.uint8)
        raw[:, :, 3] = np.arange(10, 22, dtype=np.uint8)
        source = Image.fromarray(raw)
        source.getexif()[274] = 6
        rotated = source.transpose(Image.Transpose.ROTATE_270)
        native = rotated.convert("RGB").resize((28, 48), Image.Resampling.NEAREST)
        for scale in (2, 8):
            with self.subTest(scale=scale):
                self.session.run.reset_mock()
                actual = self.engine.upscale(source, scale)
                self.session.run.assert_called_once()
                size = (rotated.width * scale, rotated.height * scale)
                expected = native.resize(size, Image.Resampling.LANCZOS)
                expected.putalpha(rotated.getchannel("A").resize(size, Image.Resampling.LANCZOS))
                np.testing.assert_array_equal(np.asarray(actual), np.asarray(expected))

    def test_invisible_rgb_cannot_bleed_into_translucent_edges(self):
        source = Image.new("RGBA", (49, 37), (0, 255, 0, 0))
        source.paste((255, 0, 0, 100), (13, 13, 35, 28))
        actual = self.engine.upscale(source, 8)
        pixels = np.asarray(actual)
        visible = pixels[:, :, 3] > 0
        self.assertTrue(np.all(pixels[visible, :3] == [255, 0, 0]))
        self.assertTrue(np.all(pixels[~visible] == 0))
        self.assertGreater(visible.sum(), 0)
        np.testing.assert_array_equal(pixels[:, :, 3], source.getchannel("A").resize(
            actual.size, Image.Resampling.LANCZOS))

    def test_fully_transparent_pixels_skip_inference(self):
        progress = Mock()
        result = self.engine.upscale(Image.new("RGBA", (3, 4), (50, 40, 90, 0)), 4, on_progress=progress)
        self.assertEqual(result.size, (12, 16))
        self.assertFalse(np.any(np.asarray(result)))
        self.make_session.assert_not_called()
        progress.assert_called_once_with(1, 1)

    def test_progress_counts_completed_model_tiles_for_all_scales(self):
        image = Image.new("RGB", (121, 118), "red")
        for scale in (2, 4, 8):
            progress = Mock()
            self.engine.upscale(image, scale, on_progress=progress)
            self.assertEqual(progress.call_args_list, [call(n, 4) for n in range(5)])

    def test_failed_tile_does_not_report_completion(self):
        progress = Mock()
        self.session.run.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            self.engine.upscale(Image.new("RGB", (80, 75)), 4, on_progress=progress)
        progress.assert_called_once_with(0, 1)

    def test_failed_or_incompatible_models_report_errors(self):
        source = Image.new("RGB", (1, 2), "white")
        self.make_session.side_effect = OSError()
        with self.assertRaisesRegex(RuntimeError, "加载"):
            self.engine.upscale(source, 4)
        self.make_session.side_effect = None
        self.session.run.side_effect = RuntimeError()
        with self.assertRaisesRegex(RuntimeError, "运行失败"):
            self.engine.upscale(source, 4)
        self.session.run.side_effect = None
        for invalid in [np.full((1, 3, 8, 4), np.nan, np.float32), np.zeros((3, 8, 4)), None]:
            self.session.run.return_value = [invalid]
            with self.subTest(invalid=type(invalid)), self.assertRaisesRegex(RuntimeError, "输出无效"):
                self.engine.upscale(source, 4)


if __name__ == "__main__":
    unittest.main()
