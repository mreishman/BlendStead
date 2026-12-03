"""Small JPEG previews of rendered frames for the dashboard."""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("blendstead.thumbs")

# Formats Pillow reads; EXR is not among them, so EXR frames get no preview yet.
PREVIEWABLE = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".tga"}
SIZE = (480, 480)


def make_thumbnail(src: Path, dest: Path) -> bool:
    if src.suffix.lower() not in PREVIEWABLE:
        return False
    try:
        from PIL import Image

        with Image.open(src) as im:
            im.thumbnail(SIZE)
            if im.mode not in ("RGB", "L"):
                background = Image.new("RGB", im.size, (24, 24, 27))
                rgba = im.convert("RGBA")
                background.paste(rgba, mask=rgba.split()[-1])
                im = background
            dest.parent.mkdir(parents=True, exist_ok=True)
            im.save(dest, "JPEG", quality=82)
        return True
    except Exception as exc:  # a preview is never worth failing an upload over
        log.warning("no thumbnail for %s: %s", src.name, exc)
        return False
