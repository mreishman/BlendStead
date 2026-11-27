"""Stands in for the blender executable in tests.

Understands the command lines BlenderExecutor builds:
  ... -b --disable-autoexec scene.blend --python-exit-code 1 --python inspect_scene.py -- --out x.json
  ... -b --disable-autoexec scene.blend --python-exit-code 1 --python task_setup.py
      -o /out/frame_#### -x 1 -f 1..3,5 -- --settings s.json

Environment knobs:
  FAKE_BLENDER_FAIL_FRAME=N  exit with code 1 when reaching frame N
  FAKE_BLENDER_FRAMES=a-b     frame range reported by inspection (default 1-7)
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


def main():
    argv = sys.argv[1:]
    blender_args = argv[: argv.index("--")] if "--" in argv else argv
    script_args = argv[argv.index("--") + 1 :] if "--" in argv else []
    script = Path(after(blender_args, "--python")).name
    blend = blender_args[blender_args.index("-b") + 2]
    if not Path(blend).is_file():
        print(f"Error: cannot read file '{blend}'")
        return 1
    print("Blender 4.5.9 (fake)")

    if script == "inspect_scene.py":
        start, end = map(int, os.environ.get("FAKE_BLENDER_FRAMES", "1-7").split("-"))
        result = {
            "blender_version": "4.5.9", "scene": "Scene", "scenes": ["Scene"],
            "engine": "CYCLES", "frame_start": start, "frame_end": end, "frame_step": 1,
            "fps": 24.0, "resolution_x": 64, "resolution_y": 36, "resolution_percentage": 100,
            "samples": 2, "output_format": "PNG", "camera": "Camera",
            "view_layers": ["ViewLayer"], "missing_files": [], "absolute_paths": [],
        }
        Path(after(script_args, "--out")).write_text(json.dumps(result))
        return 0

    settings = json.loads(Path(after(script_args, "--settings")).read_text())
    fmt = settings.get("output_format", "PNG")
    ext = {"PNG": ".png", "OPEN_EXR": ".exr", "JPEG": ".jpg"}.get(fmt, ".png")
    print(f"BLENDFARM engine=CYCLES device=CPU format={fmt}")
    pattern = after(blender_args, "-o")
    fail_at = os.environ.get("FAKE_BLENDER_FAIL_FRAME")
    for frame in parse_frames(after(blender_args, "-f")):
        if fail_at and int(fail_at) == frame:
            print(f"Fra:{frame} Mem:1M | Error: simulated crash")
            return 1
        print(f"Fra:{frame} Mem:1M | Sample 1/2")
        print(f"Fra:{frame} Mem:1M | Sample 2/2")
        path = Path(pattern.replace("####", f"{frame:04d}") + ext)
        path.write_bytes(b"\x89PNG fake frame %d" % frame)
        print(f"Saved: '{path}'")
        print(" Time: 00:00.01 (Saving: 00:00.00)")
    return 0


sys.exit(main())
