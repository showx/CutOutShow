from io import BytesIO
import hashlib
import math
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageFont
from psd_tools import PSDImage

import seal_renderer as renderer


class SealRendererTests(unittest.TestCase):
    def test_remove_paper_preserves_ink_on_white_and_leaves_text_visible(self):
        scan = Image.new("RGBA", (3, 1), "white")
        scan.putpixel((0, 0), (240, 120, 130, 255))
        scan.putpixel((2, 0), (240, 120, 130, 128))
        ink = renderer._ink(scan)
        self.assertEqual(ink.getpixel((1, 0)), (0, 0, 0, 0))
        self.assertGreater(ink.getpixel((0, 0))[3], ink.getpixel((2, 0))[3])
        white = Image.new("RGBA", scan.size, "white")
        self.assertEqual(Image.alpha_composite(white, scan).getpixel((0, 0)),
                         Image.alpha_composite(white, ink).getpixel((0, 0)))

    def test_a_matching_sample_scan_cannot_substitute_for_the_template(self):
        with tempfile.TemporaryDirectory() as directory:
            psd = Path(directory) / "seals.psd"
            source = PSDImage.new("RGB", (16, 16))
            layer = source.create_pixel_layer(Image.new("RGBA", (8, 8), "red"))
            layer.name = "示例公司"
            source.save(psd)
            with patch.dict(os.environ, STAMP_PSD_PATH=str(psd)), self.assertRaisesRegex(ValueError, "章底"):
                renderer.render_seal(layer.name)

    def test_profile_measures_the_raster_and_reads_the_type_scale(self):
        text = Image.new("RGBA", (100, 100))
        draw = ImageDraw.Draw(text)
        draw.arc((10, 10, 90, 90), 180, 360, fill="red", width=10)
        style = {"StyleRun": {"RunArray": [{"StyleSheet": {"StyleSheetData":
                 {"FontSize": 20, "HorizontalScale": 0.6}}}]}}
        layer = SimpleNamespace(topil=lambda: text, left=0, top=0, engine_dict=style,
                                transform=(0, 0.5, -0.5, 0, 0, 0))
        measured = renderer._measure_layout(layer, 10, (100, 100), 2)
        self.assertAlmostEqual(measured.span, math.pi, delta=0.1)
        self.assertAlmostEqual(measured.radius, 71, delta=2)
        self.assertEqual((measured.count, measured.font_size, measured.width_scale), (10, 20, 0.6))

    def test_all_names_use_the_clean_prepared_base_without_gimp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            psd = root / "seals.psd"
            psd.touch()
            cache = root / "seal-cache" / "v1-example"
            cache.mkdir(parents=True)
            base = Image.new("RGBA", (100, 100))
            ImageDraw.Draw(base).ellipse((40, 40, 60, 60), fill=(219, 35, 51, 180))
            base.save(cache / (hashlib.sha256(renderer.GENERIC_LAYER.encode()).hexdigest() + ".png"))
            # A pre-upgrade file matching the exact input must never enter the output.
            Image.new("RGBA", (4, 4), "blue").save(cache / (hashlib.sha256(b"EXAMPLE").hexdigest() + ".png"))
            layouts = (renderer.Layout(7, math.pi * 1.5, 35, 16, 0.65),
                       renderer.Layout(12, math.pi * 1.7, 36, 14, 0.6))
            field = Image.new("RGBA", (800, 800), (219, 35, 51, 180))
            with (patch.object(renderer, "DEFAULT_PSD", psd),
                  patch.dict(os.environ, STAMP_PSD_PATH=str(psd)),
                  patch.object(renderer, "_read_template", return_value=renderer.Template("example", b"", layouts, None)),
                  patch.object(renderer, "_gimp", side_effect=AssertionError("unexpected GIMP import")),
                  patch.object(renderer, "text_ink", return_value=field),
                  patch.object(renderer, "chinese_font", side_effect=lambda size, *_: ImageFont.load_default(size=size))):
                a = Image.open(BytesIO(renderer.render_seal("EXAMPLE")))
                b = Image.open(BytesIO(renderer.render_seal("COMPANY")))
                self.assertEqual(a.size, (800, 800))
                self.assertEqual(a.getpixel((400, 400)), b.getpixel((400, 400)))
                self.assertIsNotNone(ImageChops.difference(a.getchannel("A"), b.getchannel("A")).getbbox())
                # Choose by character count, including when extending either end of the range.
                for name, expected in [("AB", layouts[0]), ("EXAMPLE", layouts[0]),
                                       ("LONGERCOMPANY", layouts[1]), ("A" * 48, layouts[1])]:
                    by_count = renderer._typeset(base, name, layouts, field)
                    selected = renderer._typeset(base, name, [expected], field)
                    self.assertEqual(by_count.tobytes(), selected.tobytes())

    def test_optional_fields_are_style_specific_and_preserve_leading_zeroes(self):
        renderer.validate_seal_style("horgos", "شىنجاڭ", "000000000000000001")
        renderer.validate_seal_style("alternate", "", "01")
        for args in [("bad", "", ""), (None, "", ""), ("auto", "", "01"), ("alternate", "ئۇ", ""),
                     ("horgos", "ئ" * 97, ""), ("horgos", "ئۇ\n", ""),
                     ("horgos", "", "٠١"), ("horgos", "", "0" * 19), ("horgos", "", 1)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                renderer.validate_seal_style(*args)

    def test_style_catalog_reflects_supplied_editable_faces(self):
        sample = renderer.Layout(10, 4.5, 35, 16, .65)
        with patch.object(renderer, "_template", return_value=None):
            for regional, alternate, expected in [
                    (None, False, ["auto"]), (b"regional", False, ["auto", "horgos"]),
                    (b"regional", True, ["auto", "horgos", "alternate"])]:
                template = renderer.Template("test", b"generic", (sample,), regional)
                with (patch.object(renderer, "_read_template", return_value=template),
                      patch("seal_alternate.alternate_available", return_value=alternate)):
                    self.assertEqual([style["id"] for style in renderer.list_seal_styles()], expected)

    def test_regional_uses_original_sides_and_empty_optional_fields_leave_clean_paper(self):
        layout = renderer.Layout
        arcs = {"zh": [layout(10, 2.3, 72, 26, .6, 1.16, 22), layout(4, 2.3, 43, 26, .7, 1.16, 22)],
                "ug": [layout(30, 2.3, 72, 30, .5, -1.2, 23), layout(14, 2.4, 43, 30, .5, -1.3, 23)],
                "serial": [layout(13, 1.25, 85, 10, 1, math.pi, 7)]}
        base = Image.new("RGBA", (200, 200))
        ImageDraw.Draw(base).ellipse((88, 88, 112, 112), fill=(230, 60, 55, 200))
        ink = Image.new("RGBA", (800, 800), (230, 60, 55, 200))
        with patch.object(renderer, "chinese_font", side_effect=lambda size, *_: ImageFont.load_default(size=size)):
            def render(translation="", number=""):
                return renderer._regional_seal(base, arcs, "EXAMPLE", translation, number, ink).getchannel("A")

            plain = render()
            ug_box = ImageChops.difference(plain, render("شىنجاڭ تېخنىكا چەكلىك شىركىتى")).getbbox()
            self.assertIsNotNone(ug_box)
            self.assertLess(ug_box[2], 410)  # translation fills only the left-hand arcs
            serial = render(number="000123")
            digit_box = ImageChops.difference(plain, serial).getbbox()
            self.assertIsNotNone(digit_box)
            self.assertGreater(digit_box[1], 640)
            self.assertNotEqual(serial.tobytes(), render(number="123").tobytes())
            self.assertEqual(renderer._split_suffix("新疆示例有限公司", ("有限公司",)), ("新疆示例", "有限公司"))

    def test_uyghur_is_shaped_before_curving(self):
        # Lam-alif uses a connecting ligature unless a zero-width non-joiner is present.
        joined = renderer._rtl_mask("لا")
        separate = renderer._rtl_mask("ل\u200cا")
        self.assertLess(joined.width, separate.width)

    def test_ink_field_is_registered_to_stamp_and_restricted_to_new_mask(self):
        stamp = Image.new("RGBA", (48, 32))
        texture = Image.new("RGBA", stamp.size, (135, 11, 32, 200))
        ImageDraw.Draw(texture).rectangle((24, 0, 47, 31), fill=(211, 49, 68, 123))
        mask = Image.new("L", (6, 6))
        ImageDraw.Draw(mask).rectangle((1, 1, 4, 4), fill=255)
        renderer._imprint(stamp, mask, texture, (3, 10))
        renderer._imprint(stamp, mask, texture, (29, 10))
        self.assertEqual(stamp.getpixel((5, 12)), (135, 11, 32, 200))
        self.assertEqual(stamp.getpixel((31, 12)), (211, 49, 68, 123))
        self.assertEqual(stamp.getpixel((29, 10)), (0, 0, 0, 0))

    def test_gaussian_passes_spread_to_both_sides_and_preserve_solid_color(self):
        mask = Image.new("L", (20, 20), 255)
        for blend, opacity in [(b"norm", 1), (b"mul ", .4)]:
            stamp = Image.new("RGBA", (48, 48))
            ink = Image.new("RGBA", stamp.size, (235, 0, 25, 145))
            ink.info.update(print_passes=((1.5, .75), blend, opacity), native_pixel=2)
            renderer._imprint(stamp, mask, ink, (12, 12))
            self.assertGreater(stamp.getpixel((11, 22))[3], 0)
            self.assertGreater(stamp.getpixel((32, 22))[3], 0)
            self.assertEqual(stamp.getpixel((0, 0))[3], 0)
            self.assertEqual(stamp.getpixel((22, 22)), ink.getpixel((22, 22)))

    def test_serial_uses_recorded_tracking_and_preserves_leading_zeroes(self):
        from dataclasses import replace

        narrow = renderer.Layout(13, 1.2, 80, 10, 1, font_name="ArialMT")
        wide = replace(narrow, tracking=250)
        self.assertGreater(renderer._serial_mask("00123", wide).width,
                           renderer._serial_mask("00123", narrow).width)
        self.assertGreater(renderer._serial_mask("00123", wide).width, renderer._serial_mask("123", wide).width)

    def test_text_effect_choices_follow_available_template_sources(self):
        template = renderer.Template("example", b"sample", (), None)
        with (patch.object(renderer, "_template", return_value=None),
              patch.object(renderer, "_read_template", return_value=template),
              patch("seal_alternate.alternate_available", return_value=False)):
            self.assertEqual([item["id"] for item in renderer.list_text_effects()], ["template", "overprint"])
            with self.assertRaisesRegex(ValueError, "颗粒"):
                renderer.text_ink("grain", "auto")
        for effect in [None, [], "invented"]:
            with self.assertRaises(ValueError):
                renderer.validate_text_effect(effect)


if __name__ == "__main__":
    unittest.main()
