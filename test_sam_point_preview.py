import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import numpy as np
from PIL import Image

from interactive_sam import PreparedImage
from sam_point_preview import point_previews


class PointPreviewTest(unittest.TestCase):
    def test_source_and_cached_embedding_produce_same_three_preview_masks(self):
        prepared = PreparedImage((120, 80), (12, 8), np.ones((2, 3), np.float32))
        points = [{"x": 0.4, "y": 0.6}]
        engine = Mock()
        engine.encode.return_value = prepared

        def predict(image, prompt):
            self.assertEqual(image.size, prepared.size)
            self.assertEqual(image.preview_size, prepared.preview_size)
            np.testing.assert_array_equal(image.embedding, prepared.embedding)
            self.assertEqual(prompt, points)
            logits = np.arange(96, dtype=np.float32).reshape(8, 12)
            return [logits - threshold for threshold in (20, 40, 60)]

        engine.point_predictions.side_effect = predict
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "source.png"
            Image.new("RGBA", prepared.size).save(source)
            for input_file in (source, None):
                point_previews(engine, work, points, input_file)
                for i, area in enumerate((76, 56, 36)):
                    mask = work / f"mask-{i}.png"
                    with Image.open(mask) as im:
                        self.assertEqual(im.size, prepared.preview_size)
                        self.assertEqual(np.count_nonzero(im), area)
                    mask.unlink()
        engine.encode.assert_called_once()
        self.assertEqual(engine.point_predictions.call_count, 2)
