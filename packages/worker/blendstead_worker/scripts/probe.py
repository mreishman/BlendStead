"""Runs inside Blender (factory startup scene): render a tiny test image with one engine.

    blender -b --factory-startup --python probe.py -- --engine EEVEE --out result.json --image test.png
"""

import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bpy  # noqa: E402
from bf_common import arg, set_engine, setup_cycles_device  # noqa: E402

engine = arg("--engine")
image = arg("--image")
result = {"engine": engine, "ok": False, "backend": None, "gpus": [], "error": None}

scene = bpy.context.scene
scene.render.resolution_x = scene.render.resolution_y = 32
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = image


def render():
    if os.path.exists(image):
        os.remove(image)
    bpy.ops.render.render(write_still=True)
    if not os.path.exists(image):
        raise RuntimeError("render finished but wrote no image")


try:
    set_engine(scene, engine)
    if engine == "CYCLES":
        scene.cycles.samples = 1
        backend, gpus = setup_cycles_device(scene)
        try:
            render()
            result["backend"], result["gpus"] = backend, gpus
        except Exception:
            if backend is None:
                raise
            setup_cycles_device(scene, allow_gpu=False)  # GPU broken: is the CPU fine?
            render()
            result["error"] = f"GPU backend {backend} failed; using CPU"
    else:
        if engine == "EEVEE":
            scene.eevee.taa_render_samples = 1
        render()
    result["ok"] = True
except Exception as exc:
    result["error"] = f"{type(exc).__name__}: {exc}"
    traceback.print_exc()

with open(arg("--out"), "w", encoding="utf-8") as f:
    json.dump(result, f)
print("BLENDSTEAD probe", json.dumps(result))
