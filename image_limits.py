"""Startup-configured decoded image limits shared by preview operations."""

from dataclasses import dataclass


MAX_SOURCE_PIXELS = 24_000_000
MAX_OUTPUT_PIXELS = 36_000_000


@dataclass(frozen=True)
class ImageLimits:
    max_source_pixels: int = MAX_SOURCE_PIXELS
    max_output_pixels: int = MAX_OUTPUT_PIXELS


_limits = ImageLimits()


def configure_image_limits(max_source_pixels, max_output_pixels):
    """Apply both limits before accepting requests."""
    global _limits
    for name, count, ceiling in (("原图", max_source_pixels, MAX_SOURCE_PIXELS),
                                 ("放大结果", max_output_pixels, MAX_OUTPUT_PIXELS)):
        if type(count) is not int or not 1 <= count <= ceiling:
            raise ValueError(f"{name}像素上限须为 1 至 {ceiling} 的整数")
    _limits = ImageLimits(max_source_pixels, max_output_pixels)


def get_image_limits():
    return _limits


def check_source_size(size):
    width, height = size
    if min(size) < 1 or max(size) > 8192:
        raise ValueError("图片单边须在 1 至 8192 像素之间")
    if width * height > _limits.max_source_pixels:
        raise ValueError(f"原图不能超过 {_limits.max_source_pixels:,} 像素，请缩小原图")
