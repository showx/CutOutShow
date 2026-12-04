"""Executed inside GIMP's Python console by seal_renderer."""

import os
from pathlib import Path

from gi.repository import Gimp, Gio


def open_image(path):
    return Gimp.file_load(Gimp.RunMode.NONINTERACTIVE, Gio.File.new_for_path(str(path)))


def export(image, path):
    if not Gimp.file_save(Gimp.RunMode.NONINTERACTIVE, image, Gio.File.new_for_path(str(path))):
        raise RuntimeError("GIMP could not export the stamp layer")


def isolate(layers, names):
    found = set()
    for layer in layers:
        name = layer.get_name()
        if name in names:
            found.add(name)
            layer.set_visible(True)
        else:
            children = isolate(layer.get_children() or [], names)
            layer.set_visible(bool(children))
            found.update(children)
    return found


def run():
    folder = Path(os.environ["CUTOUT_SEAL_JOB"])
    image = open_image(folder / "base.psb")
    # The standalone template's upright star covers the old star with a white
    # rectangle. seal_alternate.clean_face removes its scanned text before caching.
    wanted = {"auto": {"环", "图层 2"}, "horgos": {"图层 3"},
              "alternate": {"图层 0", "矩形 1", "图层 3"}}[os.environ["CUTOUT_SEAL_STYLE"]]
    if isolate(image.get_layers(), wanted) != wanted:
        raise ValueError("Generic smart object lacks its original ring/star layers")
    export(image, folder / "base.png")
    image.delete()
    (folder / "complete").touch()


run()
