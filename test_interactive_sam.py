import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from interactive_sam import EfficientSam


class EfficientSamTests(unittest.TestCase):
    def setUp(self):
        self.encoder = Mock()
        self.decoder = Mock()
        self.embedding = np.zeros((1, 256, 64, 64), np.float32)
        self.encoder.run.return_value = [self.embedding]

        def decode(_, inputs):
            ph, pw = inputs["orig_im_size"]
            logits = np.zeros((1, 1, 3, ph, pw), dtype=np.float32) - 3
            logits[0, 0, 1, :, pw // 2:] = 3
            return logits, np.array([[[.1, .8, .2]]], dtype=np.float32)

        self.decoder.run.side_effect = decode
        session_patch = patch("onnxruntime.InferenceSession", side_effect=[self.encoder, self.decoder])
        self.session = session_patch.start()
        self.addCleanup(session_patch.stop)
        self.model = EfficientSam("encoder.onnx", "decoder.onnx")

    def test_one_encoding_for_multiple_boxes_and_reused_sessions(self):
        self.session.assert_not_called()
        job = self.model.encode(Image.new("RGB", (240, 1200), (255, 127, 0)))
        self.assertEqual(job.preview_size, (205, 1024))
        pixels = self.encoder.run.call_args.args[1]["batched_images"]
        self.assertEqual(pixels.shape, (1, 3, 1024, 205))
        np.testing.assert_allclose(pixels[0, :, 0, 0], [1, 127 / 255, 0])
        box = dict(x=.25, y=.25, width=.5, height=.5)
        mask = self.model.box(job, box)
        inputs = self.decoder.run.call_args.args[1]
        self.assertIs(inputs["image_embeddings"], self.embedding)
        np.testing.assert_equal(inputs["batched_point_labels"], [[[2, 3]]])
        np.testing.assert_allclose(inputs["batched_point_coords"], [[[[51.25, 256], [153.75, 768]]]])
        self.assertEqual(mask.mode, "L")
        self.assertEqual(mask.size, (240, 1200))
        self.assertEqual(mask.getbbox()[1:], (300, 180, 900))
        self.assertEqual(mask.getpixel((70, 550)), 0)
        self.assertEqual(mask.getpixel((170, 550)), 255)
        self.assertEqual(sorted(np.unique(mask)), [0, 255])
        full = self.model.box(job, dict(x=0, y=0, width=1, height=1))
        self.assertEqual(full.getpixel((239, 1199)), 255)
        self.encoder.run.assert_called_once()
        self.assertEqual(self.decoder.run.call_count, 2)
        self.model.encode(Image.new("RGB", (7, 9)))
        self.assertEqual(self.session.call_count, 2)

    def test_transparent_source_neutralizes_hidden_rgb(self):
        image = Image.new("RGBA", (9, 7), (255, 0, 200, 0))
        image.putpixel((2, 3), (50, 100, 150, 255))
        self.model.encode(image)
        data = self.encoder.run.call_args.args[1]["batched_images"][0]
        np.testing.assert_allclose(data[:, 0, 0], np.array([127, 127, 127]) / 255)
        np.testing.assert_allclose(data[:, 3, 2], np.array([50, 100, 150]) / 255)

    def test_points_are_positive_and_ranked_candidates_cover_the_full_image(self):
        job = self.model.encode(Image.new("RGB", (20, 10)))
        logits = np.full((1, 1, 3, 10, 20), -3, dtype=np.float32)
        for index in range(3):
            logits[0, 0, index, :, index * 5:(index + 1) * 5] = 3
        self.decoder.run.side_effect = None
        self.decoder.run.return_value = [logits, np.array([[[.1, .8, .2]]])]
        predictions = self.model.point_predictions(job, [{"x": .75, "y": .2}, {"x": 1, "y": 1}])
        args = self.decoder.run.call_args.args[1]
        np.testing.assert_equal(args["batched_point_labels"], [[[1, 1]]])
        np.testing.assert_equal(args["batched_point_coords"], [[[[15, 2], [19, 9]]]])
        for index, left in enumerate((5, 10, 0)):
            mask = self.model.point_mask(job, predictions, index)
            self.assertEqual(mask.getbbox(), (left, 0, left + 5, 10))
        self.encoder.run.assert_called_once()
        self.decoder.run.assert_called_once()

    def test_invalid_points_or_candidate_skip_inference(self):
        job = self.model.encode(Image.new("RGB", (20, 10)))
        first = {"x": .2, "y": .1}
        for points in (None, [], [first] * 7, [1], [{"x": False, "y": 0}],
                       [{"x": .2}], [{"x": .2, "y": float("nan")}], [{"x": 2, "y": .1}]):
            with self.subTest(points=points), self.assertRaises(ValueError):
                self.model.points(job, points)
        for candidate in (-1, 3, True, 1.2, "1"):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                self.model.points(job, [first], candidate)
        self.decoder.run.assert_not_called()

    def test_invalid_selection_skips_decoder(self):
        job = self.model.encode(Image.new("RGB", (21, 21)))
        valid = dict(x=.2, y=.1, width=.7, height=.8)
        for patch_ in ({"x": -.1}, {"y": float("nan")}, {"width": 0}, {"height": 1},
                       {"width": True}, {"x": "a"}, {"width": 1e-30}):
            with self.subTest(patch_=patch_), self.assertRaises(ValueError):
                self.model.box(job, {**valid, **patch_})
        self.decoder.run.assert_not_called()

    def test_model_error_is_distinct_from_bad_box(self):
        job = self.model.encode(Image.new("RGB", (41, 23)))
        box = dict(x=0, y=0, width=1, height=1)
        self.decoder.run.side_effect = OSError("bad model")
        with self.assertRaises(RuntimeError):
            self.model.box(job, box)
