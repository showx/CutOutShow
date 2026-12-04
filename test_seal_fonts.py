import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fontTools.ttLib import TTCollection, TTFont, newTable

import seal_fonts


def font_collection(path, names):
    collection = TTCollection()
    for name in names:
        font = TTFont()
        font["name"] = newTable("name")
        font["name"].names = []
        font["name"].setName(name, 6, 3, 1, 0x409)
        collection.fonts.append(font)
    collection.save(path)
    collection.close()


class SealFontTests(unittest.TestCase):
    def test_resolve_postscript_name_and_collection_index_independently_of_filename(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "vendor.ttc"
            font_collection(path, ["FirstFace", "SongTi_GB2312", "SimHei"])
            with (patch.object(seal_fonts, "_font_files", return_value=[path]),
                  patch.dict(os.environ, STAMP_FONT_PATH=""),
                  patch.object(seal_fonts.ImageFont, "truetype") as load):
                seal_fonts._installed_fonts.cache_clear()
                self.addCleanup(seal_fonts._installed_fonts.cache_clear)
                self.assertEqual(seal_fonts.find_source_font("SongTi_GB2312"), (path, 1))
                self.assertEqual([f["id"] for f in seal_fonts.list_seal_fonts()], ["template", "sans"])
                seal_fonts.chinese_font(100)
                load.assert_called_once_with(str(path), size=100, index=1)
                seal_fonts.chinese_font(72, source_name="FirstFace")
                load.assert_called_with(str(path), size=72, index=0)
                with self.assertRaisesRegex(ValueError, "未安装"):
                    seal_fonts.chinese_font(80, "kai")

    def test_custom_collection_selects_simplified_chinese_face(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "renamed.ttc"
            font_collection(path, ["NotoSerifCJKjp-Regular", "NotoSerifCJKsc-Regular"])
            with (patch.dict(os.environ, STAMP_FONT_PATH=str(path)),
                  patch.object(seal_fonts.ImageFont, "truetype") as load):
                seal_fonts.chinese_font(54)
                load.assert_called_once_with(str(path), size=54, index=1)
