"""Resolve the typefaces used in stamp text against the local font installation."""

from contextlib import ExitStack
from functools import lru_cache
import os
from pathlib import Path
import struct
import sys

from fontTools.ttLib import TTCollection, TTFont, TTLibError
from PIL import ImageFont


_PSD_CHINESE = "SongTi_GB2312"
_FACES = {
    "template": (_PSD_CHINESE, "SimSun", "NotoSerifCJKsc-Regular", "SourceHanSerifSC-Regular", "STSongti-SC-Regular", "STSong",
                 "MicrosoftYaHei", "NotoSansCJKsc-Regular", "PingFangSC-Regular"),
    "sans": ("SimHei", "MicrosoftYaHei", "NotoSansCJKsc-Regular", "SourceHanSansSC-Regular", "PingFangSC-Regular"),
    "kai": ("KaiTi", "KaiTi_GB2312", "STKaiti", "STKaitiSC-Regular", "ARPLUKaiCN"),
    "fangsong": ("FangSong", "FangSong_GB2312", "STFangsong"),
}
_LABELS = {"sans": "黑体", "kai": "楷体", "fangsong": "仿宋"}
_LOCAL_NAMES = {"SimSun": "宋体", "NotoSerifCJKsc-Regular": "Noto 宋体", "SourceHanSerifSC-Regular": "思源宋体",
                "MicrosoftYaHei": "微软雅黑", "NotoSansCJKsc-Regular": "Noto 黑体"}
_EXTENSIONS = {".ttf", ".otf", ".ttc", ".otc"}


def _font_dirs():
    if os.name == "nt":
        return [
            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Microsoft/Windows/Fonts",
            Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
            Path(os.environ.get("CommonProgramFiles", "C:/Program Files/Common Files")) / "Adobe/Fonts",
            Path(os.environ.get("CommonProgramFiles(x86)", "C:/Program Files (x86)/Common Files")) / "Adobe/Fonts",
        ]
    if sys.platform == "darwin":
        return [Path.home() / "Library/Fonts", Path("/Library/Fonts"), Path("/System/Library/Fonts")]
    return [Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "fonts",
            Path.home() / ".fonts", Path("/usr/local/share/fonts"), Path("/usr/share/fonts")]


def _font_names(path):
    """Read only the name table. Collection members have distinct PostScript names."""
    with ExitStack() as stack:
        source = stack.enter_context(path.open("rb"))
        if path.suffix.lower() in {".ttc", ".otc"}:
            fonts = stack.enter_context(TTCollection(source, lazy=True)).fonts
        else:
            fonts = (stack.enter_context(TTFont(source, lazy=True)),)
        return [(index, font["name"].getDebugName(6)) for index, font in enumerate(fonts)]


def _font_files():
    for folder in _font_dirs():
        if folder.is_dir():
            yield from (path for path in sorted(folder.rglob("*")) if path.suffix.lower() in _EXTENSIONS)
    if os.name == "nt":
        import winreg

        # Windows also registers fonts installed outside the usual fonts folders.
        key = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, key) as fonts:
                    for i in range(winreg.QueryInfoKey(fonts)[1]):
                        _, value, kind = winreg.EnumValue(fonts, i)
                        if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                            path = Path(os.path.expandvars(value))
                            if path.is_absolute() and path.suffix.lower() in _EXTENSIONS:
                                yield path
            except OSError:
                continue


@lru_cache(maxsize=1)
def _installed_fonts():
    names = {}
    for path in dict.fromkeys(_font_files()):
        try:
            for index, name in _font_names(path):
                if name:
                    names.setdefault(name.casefold(), (path, index))
        except (OSError, TTLibError, KeyError, ValueError, struct.error):
            continue
    return names


def find_source_font(postscript_name):
    return _installed_fonts().get(postscript_name.casefold())


def validate_seal_font(face):
    if not isinstance(face, str) or face not in _FACES:
        raise ValueError("请选择可用的中文字体。")


def _resolved(face, source_name=_PSD_CHINESE):
    # Keep the existing installation's font override for the default face.
    configured = os.environ.get("STAMP_FONT_PATH")
    if face == "template" and configured and (path := Path(configured)).is_file():
        try:
            faces = _font_names(path)
        except (OSError, TTLibError, KeyError, ValueError, struct.error) as exc:
            raise ValueError("无法读取 STAMP_FONT_PATH 指定的字体文件。") from exc
        if not faces:
            raise ValueError("指定的印章字体文件中没有可用字形。")
        # Noto's first collection member is Japanese. Select SC when available.
        index, name = next((entry for entry in faces if entry[1] and "cjksc" in entry[1].casefold()), faces[0])
        return path, index, name or path.stem
    candidates = _FACES[face]
    if face == "template" and source_name and source_name != _PSD_CHINESE:
        candidates = (source_name, *candidates)
    for name in candidates:
        found = find_source_font(name)
        if found is not None:
            return found[0], found[1], name
    return None


def list_seal_fonts():
    options = []
    for face in _FACES:
        resolved = _resolved(face)
        if face == "template":
            label = "模板宋体"
            if resolved and resolved[2] != _PSD_CHINESE:
                actual = _LOCAL_NAMES.get(resolved[2], resolved[2])
                label = f"跟随模板（本机{actual}）"
        elif resolved:
            label = _LABELS[face]
        else:
            continue
        options.append({"id": face, "label": label})
    return options


def chinese_font(size, face="template", source_name=_PSD_CHINESE):
    validate_seal_font(face)
    resolved = _resolved(face, source_name)
    if resolved is None:
        if face == "template":
            raise RuntimeError("缺少中文字体，请安装中文字体或配置 STAMP_FONT_PATH。")
        raise ValueError("当前系统未安装所选中文字体，请重新选择。")
    path, index, _ = resolved
    return ImageFont.truetype(str(path), size=size, index=index)
