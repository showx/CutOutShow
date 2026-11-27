"""Produce the three EfficientSAM point previews for the image editor."""

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image

from glow_cli import read_source_image
from interactive_sam import EfficientSam, PreparedImage


def point_previews(engine, work, points, source=None):
    cache = work / "image.npz"
    if source is not None:
        prepared = engine.encode(read_source_image(source))
        np.savez(cache, size=prepared.size, preview_size=prepared.preview_size, embedding=prepared.embedding)
    else:
        with np.load(cache, allow_pickle=False) as data:
            prepared = PreparedImage(tuple(data["size"]), tuple(data["preview_size"]), data["embedding"])
    for index, prediction in enumerate(engine.point_predictions(prepared, points)):
        if not np.isfinite(prediction).all():
            raise RuntimeError("点选模型输出异常")
        mask = Image.fromarray(prediction >= 0)
        mask.save(work / f"mask-{index}.png", compress_level=1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoder", required=True)
    parser.add_argument("--decoder", required=True)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--points", required=True, type=json.loads)
    parser.add_argument("--work", required=True, type=Path)
    args = parser.parse_args()
    point_previews(EfficientSam(args.encoder, args.decoder), args.work, args.points, args.input)
