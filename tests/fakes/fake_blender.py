"""Stands in for the blender executable in tests.

Understands the command lines BlenderExecutor builds:
  ... -b --disable-autoexec scene.blend --python-exit-code 1 --python inspect_scene.py -- --out x.json
  ... -b --disable-autoexec scene.blend --python-exit-code 1 --python task_setup.py
      -o /out/frame_#### -x 1 -f 1..3,5 -- --settings s.json
  ... -b --factory-startup --python-exit-code 1 --python merge_tiles.py -- --spec t.json --out f.png
      (runs the real merge script)

Tiles are real PNGs whose pixel colour encodes its position in the full image
(R = x mod 256, G = y-from-top mod 256), so a stitched image can be checked
pixel by pixel.

Environment knobs:
  FAKE_BLENDER_FAIL_FRAME=N  exit with code 1 when reaching frame N
  FAKE_BLENDER_FRAMES=a-b     frame range reported by inspection (default 1-7)
  FAKE_BLENDER_RES=WxH        resolution reported by inspection (default 64x36)
  FAKE_BLENDER_MISSING=a,b    missing files reported by inspection
  FAKE_BLENDER_SCENES=A:1-7,B:1-3,C:1-2:nocam   scenes and frame ranges (default: one "Scene")
"""

import json
import os
import sys
from pathlib import Path


def after(args, flag):
    return args[args.index(flag) + 1]


def parse_frames(spec):
    frames = []
    for part in spec.split(","):
        if ".." in part:
            a, b = part.split("..")
            frames.extend(range(int(a), int(b) + 1))
        else:
            frames.append(int(part))
    return frames


def position_image(width, height, rect, full_height):
    """Image of rect (Blender coords, bottom-left origin) whose colours encode global position."""
    from PIL import Image

    x0, y0, x1, y1 = rect
    img = Image.new("RGB", (x1 - x0, y1 - y0))
    top = full_height - y1
    img.putdata([((x0 + x) % 256, (top + y) % 256, 77) for y in range(y1 - y0) for x in range(x1 - x0)])
    return img


def merge(script):
    """Run the real merge_tiles.py (OpenImageIO is a dev dependency), as Blender would."""
    import runpy

    runpy.run_path(script, run_name="__main__")
    return 0


def main():
    argv = sys.argv[1:]
    blender_args = argv[: argv.index("--")] if "--" in argv else argv
    script_args = argv[argv.index("--") + 1 :] if "--" in argv else []
    script = Path(after(blender_args, "--python")).name
    print("Blender 4.5.9 (fake)")
    if script == "merge_tiles.py":
        return merge(after(blender_args, "--python"))
    if script == "encode_video.py":
        spec = json.loads(Path(after(script_args, "--spec")).read_text())
        assert all(Path(f).is_file() for f in spec["frames"]), "frames missing"
        Path(after(script_args, "--out")).write_bytes(b"ftypmp42 fake video of %d frames" % len(spec["frames"]))
        print(f"BLENDSTEAD encoded {len(spec['frames'])} frames")
        return 0

    blend = blender_args[blender_args.index("-b") + 2]
    if not Path(blend).is_file():
        print(f"Error: cannot read file '{blend}'")
        return 1

    if script == "inspect_scene.py":
        start, end = map(int, os.environ.get("FAKE_BLENDER_FRAMES", "1-7").split("-"))
        rx, ry = map(int, os.environ.get("FAKE_BLENDER_RES", "64x36").split("x"))
        result = {
            "blender_version": "4.5.9", "scene": "Scene", "scenes": ["Scene"],
            "engine": "CYCLES", "frame_start": start, "frame_end": end, "frame_step": 1,
            "fps": 24.0, "resolution_x": rx, "resolution_y": ry, "resolution_percentage": 100,
            "samples": 2, "output_format": "PNG", "camera": "Camera",
            "view_layers": ["ViewLayer"], "missing_files": [m for m in os.environ.get("FAKE_BLENDER_MISSING", "").split(",") if m], "absolute_paths": [],
            "frame_current": start, "uses_compositor": False,
        }
        if spec := os.environ.get("FAKE_BLENDER_SCENES"):
            details = []
            for item in spec.split(","):
                name, rng, *flags = item.split(":")
                a, b = map(int, rng.split("-"))
                details.append({"name": name, "engine": "CYCLES", "frame_start": a, "frame_end": b, "frame_step": 1,
                                "frame_current": a, "fps": 24.0, "resolution_x": rx, "resolution_y": ry,
                                "resolution_percentage": 100, "samples": 2, "output_format": "PNG",
                                "camera": None if "nocam" in flags else "Camera", "uses_compositor": False})
            first = details[0]
            result.update(scene=first["name"], scenes=[d["name"] for d in details], scene_details=details,
                          frame_start=first["frame_start"], frame_end=first["frame_end"])
        Path(after(script_args, "--out")).write_text(json.dumps(result))
        return 0

    settings = json.loads(Path(after(script_args, "--settings")).read_text())
    fmt = settings.get("output_format", "PNG")
    ext = {"PNG": ".png", "OPEN_EXR": ".exr", "JPEG": ".jpg", "TIFF": ".tif", "WEBP": ".webp"}.get(fmt, ".png")
    scene = after(blender_args, "-S") if "-S" in blender_args else "Scene"
    print(f"BLENDSTEAD scene={scene!r} engine=CYCLES device=CPU format={fmt} image={settings.get('image')}")
    pattern = after(blender_args, "-o")
    fail_at = os.environ.get("FAKE_BLENDER_FAIL_FRAME")
    tile = settings.get("tile")
    for frame in parse_frames(after(blender_args, "-f")):
        if fail_at and int(fail_at) == frame:
            print(f"Fra:{frame} Mem:1M | Error: simulated crash")
            return 1
        print(f"Fra:{frame} Mem:1M | Sample 1/2")
        print(f"Fra:{frame} Mem:1M | Sample 2/2")
        path = Path(pattern.replace("####", f"{frame:04d}") + ext)
        if tile:
            position_image(tile["width"], tile["height"], tile["render_rect"], tile["height"]).save(path, "PNG")
        else:
            body = b"\x89PNG fake frame %d" % frame
            path.write_bytes(body + (b" of %s" % scene.encode() if "-S" in blender_args else b""))
        print(f"Saved: '{path}'")
        print(" Time: 00:00.01 (Saving: 00:00.00)")
    return 0


sys.exit(main())
