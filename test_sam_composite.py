import io
import json
import unittest
from unittest.mock import Mock

from PIL import Image

from glow_cli import process_image
from sam_composite import compose_request, compose_selection


def png(image):
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


class SamCompositeTests(unittest.TestCase):
    def test_point_task_uses_requested_candidate_across_whole_image(self):
        source = Image.new("RGBA", (8, 3), (241, 91, 48, 17))
        mask = Image.new("L", source.size)
        mask.paste(255, (3, 1, 8, 3))
        engine = Mock()
        engine.points.return_value = mask
        points = [{"x": .5, "y": .6}]
        for action in ("keep", "remove"):
            image = process_image(io.BytesIO(png(source)), mode="sam-point", sam_engine=engine,
                                  sam_action=action, sam_points=points, sam_candidate=2)
            engine.points.assert_called_with(engine.encode.return_value, points, 2)
            self.assertEqual(image.size, source.size)
            outside, inside = (1, 1), (7, 2)
            visible, hidden = (inside, outside) if action == "keep" else (outside, inside)
            self.assertEqual(image.getpixel(visible), source.getpixel(visible))
            self.assertEqual(image.getpixel(hidden)[3], 0)

    def test_image_task_uses_the_selected_box_and_preserves_the_source_alpha(self):
        source = Image.new("RGBA", (6, 2), (59, 133, 255, 17))
        box = {"x": 0, "y": 0, "width": .5, "height": 1}
        engine = Mock()
        engine.box.return_value = Image.new("L", source.size, 255)
        for action in ("keep", "remove"):
            image = process_image(io.BytesIO(png(source)), mode="sam", sam_engine=engine, sam_action=action, sam_box=box)
            engine.box.assert_called_with(engine.encode.return_value, box)
            clear, visible = ((1, 0), (4, 0)) if action == "remove" else ((4, 0), (1, 0))
            self.assertEqual(image.getpixel(clear), (0, 0, 0, 0))
            self.assertEqual(image.getpixel(visible), source.getpixel(visible))
        erase = {"width": .5, "erase": True, "points": [{"x": 0, "y": 0}]}
        retouched = process_image(io.BytesIO(png(source)), [erase], mode="sam",
                                  sam_engine=engine, sam_action="keep", sam_box=box)
        self.assertEqual(retouched.getpixel((0, 0))[3], 0)
        self.assertEqual(retouched.getpixel((2, 1)), source.getpixel((2, 1)))

    def test_add_only_restores_missing_coverage_and_keeps_original_colors_elsewhere(self):
        source = Image.new("RGBA", (4, 2), (21, 37, 89, 150))
        base = Image.new("RGBA", source.size, (13, 147, 87, 2))
        base.putpixel((2, 1), (99, 77, 111, 255))
        mask = Image.new("L", source.size, 255)
        box = {"x": .25, "y": 0, "width": .5, "height": 1}
        result = compose_selection(source, base, mask, "keep", box)
        self.assertEqual(result.getpixel((1, 1)), source.getpixel((1, 1)))
        self.assertEqual(result.getpixel((2, 1)), base.getpixel((2, 1)))
        for x in (0, 3):
            self.assertEqual(result.getpixel((x, 0)), (13, 147, 87, 2))
        self.assertEqual(base.getpixel((1, 1)), (13, 147, 87, 2))

    def test_isolated_partial_alpha_survives_upload_fallback_even_if_cached_image_changed(self):
        source = Image.new("RGBA", (2, 1), (231, 36, 77, 5))
        mask = Image.new("L", source.size)
        mask.putpixel((1, 0), 255)
        original, selection = png(source), png(mask)
        header = {"id": "stale", "action": "keep", "base": "empty",
                  "box": {"x": 0, "y": 0, "width": 1, "height": 1},
                  "sourceBytes": len(original), "baseBytes": 0, "maskBytes": len(selection)}
        request = json.dumps(header).encode() + b"\n" + original + selection
        reply = compose_request(io.BytesIO(request), len(request), lambda _: self.fail("use provided source"))
        with Image.open(io.BytesIO(reply)) as result:
            self.assertEqual(result.getpixel((0, 0)), (0, 0, 0, 0))
            self.assertEqual(result.getpixel((1, 0)), (231, 36, 77, 5))

    def test_point_composition_uses_full_mask_and_handles_empty_candidate(self):
        source = Image.new("RGBA", (9, 3), (118, 43, 92, 19))
        mask = Image.new("L", source.size)
        base = Image.new("RGBA", source.size, (23, 104, 67, 0))
        for action, expected in (("keep", Image.new("RGBA", source.size)), ("remove", source)):
            self.assertEqual(compose_selection(source, None, mask, action).tobytes(), expected.tobytes())
            self.assertEqual(compose_selection(source, base, mask, action).tobytes(), base.tobytes())
        mask.putpixel((0, 0), 255)
        mask.putpixel((8, 2), 255)
        restored = compose_selection(source, base, mask, "keep")
        for position in ((0, 0), (8, 2)):
            self.assertEqual(restored.getpixel(position), source.getpixel(position))
        self.assertEqual(restored.getpixel((4, 1)), base.getpixel((4, 1)))
