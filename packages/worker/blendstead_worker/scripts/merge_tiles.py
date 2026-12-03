"""Stitch rendered tiles. Runs inside Blender for its bundled OpenImageIO, but
uses nothing else from Blender, so any Python with OpenImageIO can run it (tests do).

    blender -b --factory-startup --python merge_tiles.py -- --spec tiles.json --out frame_0001.png

tiles.json: {"width": W, "height": H, "tiles": [{"path", "rect", "render_rect"}, ...]}
Rectangles are in Blender's convention (origin bottom-left, end exclusive);
each tile image covers its render_rect, of which only rect is kept.
Pixels are copied in their native type, so 8/16-bit and float stay exact.
"""

import json
import os
import sys

import OpenImageIO as oiio


def arg(name):
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    return argv[argv.index(name) + 1]


def main():
    with open(arg("--spec"), encoding="utf-8") as f:
        spec = json.load(f)
    width, height = spec["width"], spec["height"]
    tiles = spec["tiles"]
    if not tiles:
        raise SystemExit("no tiles to merge")

    first = oiio.ImageBuf(tiles[0]["path"])
    out_spec = oiio.ImageSpec(first.spec())
    out_spec.width, out_spec.height = width, height
    out_spec.full_width, out_spec.full_height = width, height
    out_spec.x = out_spec.y = out_spec.full_x = out_spec.full_y = 0
    merged = oiio.ImageBuf(out_spec)  # zero-filled

    covered = 0
    for tile in tiles:
        src = oiio.ImageBuf(tile["path"])
        s = src.spec()
        rx0, ry0, rx1, ry1 = tile["render_rect"]
        x0, y0, x1, y1 = tile["rect"]
        if (s.width, s.height) != (rx1 - rx0, ry1 - ry0):
            raise SystemExit(f"{tile['path']}: is {s.width}x{s.height}, expected "
                             f"{rx1 - rx0}x{ry1 - ry0}")
        if s.nchannels != out_spec.nchannels:
            raise SystemExit(f"{tile['path']}: {s.nchannels} channels, first tile has {out_spec.nchannels}")
        # Image rows run top-down; Blender's rectangles bottom-up. The tile image
        # covers render_rect, so its pixel (0, 0) belongs at (rx0, height - ry1).
        left, top = x0 - rx0, ry1 - y1
        roi = oiio.ROI(left, left + (x1 - x0), top, top + (y1 - y0), 0, 1, 0, s.nchannels)
        # paste() offsets the source's own coordinates, not the ROI's corner:
        # src(x, y) lands on dst(x + xbegin, y + ybegin) for (x, y) inside roi.
        if not oiio.ImageBufAlgo.paste(merged, rx0, height - ry1, 0, 0, src, roi):
            raise SystemExit(f"paste failed for {tile['path']}: {oiio.geterror()}")
        covered += (x1 - x0) * (y1 - y0)

    if covered != width * height:
        raise SystemExit(f"tiles cover {covered} of {width * height} pixels")
    if not merged.write(arg("--out")):
        raise SystemExit(f"could not write {arg('--out')}: {merged.geterror()}")
    print(f"BLENDSTEAD merged {len(tiles)} tiles into {width}x{height} {os.path.basename(arg('--out'))}")


main()
