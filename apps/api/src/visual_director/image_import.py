"""Validate uploads without rewriting pixels, frame timing or loop metadata."""
from __future__ import annotations

import struct
from io import BytesIO

from PIL import Image


_FORMATS = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
    "GIF": ("image/gif", ".gif"),
}
SOURCE_MIME_TYPES = {suffix: mime for mime, suffix in _FORMATS.values()} | {".jpeg": "image/jpeg"}
_STATIC_COVER_REQUIRED = "封面请使用 PNG、JPEG 或 WebP 静图。"

# Local decoder budgets, not limits set by WeChat. Even a tiny changed region
# requires Pillow and the browser to composite onto the full logical canvas.
MAX_GIF_PIXELS = 16_000_000
MAX_GIF_FRAMES = 500
MAX_GIF_TOTAL_PIXELS = 250_000_000


class ImageImportError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def _palette_size(flags: int) -> int:
    return 3 << ((flags & 7) + 1) if flags & 128 else 0


def _gif_frame_count(data: bytes) -> int:
    """Check geometry and block boundaries before invoking the decoder.

    Pillow can treat an incomplete later frame as EOF or expand the canvas
    during seek. Count descriptors first; leave LZW/pixel decoding to Pillow.
    """
    width, height, flags = struct.unpack_from("<HHB", data, 6)
    pixels = width * height
    if not pixels:
        raise ValueError
    if pixels > MAX_GIF_PIXELS:
        raise ImageImportError(413, "image_too_large", "GIF 分辨率过高，请缩小后重试。")
    offset = 13 + _palette_size(flags)
    frames = 0
    while offset < len(data):
        marker = data[offset]
        if marker == 0x3B and frames and offset + 1 == len(data):  # trailer
            return frames
        if marker == 0x21:  # extension and its label
            # Graphic control has exactly one four-byte block, then a terminator.
            if data[offset + 1] == 0xF9 and (data[offset + 2] != 4 or data[offset + 7] != 0):
                raise ValueError
            offset += 2
        elif marker == 0x2C:  # frame descriptor
            frames += 1
            if frames > MAX_GIF_FRAMES or frames * pixels > MAX_GIF_TOTAL_PIXELS:
                raise ImageImportError(413, "image_too_large", "GIF 帧数或总像素过多，请缩短动图或降低分辨率。")
            x, y, w, h, flags = struct.unpack_from("<HHHHB", data, offset + 1)
            if not w or not h or x + w > width or y + h > height:
                raise ValueError
            offset += 10 + _palette_size(flags)
            if not 2 <= data[offset] <= 8:  # GIF LZW minimum code size
                raise ValueError
            offset += 1
        else:
            raise ValueError
        # Extensions and image data both consist of length-prefixed sub-blocks.
        while size := data[offset]:
            offset += 1 + size
        offset += 1
    raise ValueError


def inspect_upload(data: bytes, *, allow_gif: bool) -> tuple[int, int, str, str]:
    """Return width, height, MIME and suffix from bytes, not the supplied filename."""
    try:
        frames = 1
        if data.startswith((b"GIF87a", b"GIF89a")):
            if not allow_gif:
                raise ImageImportError(415, "unsupported_image_type", _STATIC_COVER_REQUIRED)
            frames = _gif_frame_count(data)
        with Image.open(BytesIO(data)) as image:
            fmt = image.format
            if fmt not in _FORMATS:
                supported = "PNG、JPEG、WebP 或 GIF" if allow_gif else "PNG、JPEG 或 WebP"
                raise ImageImportError(415, "unsupported_image_type", f"请使用 {supported} 图片。")
            # PNG and WebP can contain animation despite using a still-image MIME type.
            if not allow_gif and getattr(image, "is_animated", False):
                raise ImageImportError(415, "unsupported_image_type", _STATIC_COVER_REQUIRED)
            image.verify()
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            for index in range(frames):
                if index:
                    image.seek(index)
                image.load()
        return width, height, *_FORMATS[fmt]
    except (OSError, EOFError, IndexError, SyntaxError, ValueError, struct.error, Image.DecompressionBombError) as exc:
        raise ImageImportError(422, "invalid_image", "图片损坏或不完整，请检查后重新上传。") from exc
