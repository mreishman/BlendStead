"""Runs inside Blender before rendering: apply job settings and choose the device.

    blender -b scene.blend --python task_setup.py -o ... -f ... -- --settings settings.json
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bpy  # noqa: E402
from bf_common import arg, set_engine, setup_cycles_device  # noqa: E402


def main():
    with open(arg("--settings"), encoding="utf-8") as f:
        settings = json.load(f)
    scene = bpy.context.scene
    render = scene.render

    if settings.get("engine"):
        set_engine(scene, settings["engine"])
    if settings.get("samples"):
        if render.engine == "CYCLES":
            scene.cycles.samples = settings["samples"]
        elif render.engine.startswith("BLENDER_EEVEE"):
            scene.eevee.taa_render_samples = settings["samples"]
    if settings.get("resolution_pct"):
        render.resolution_percentage = settings["resolution_pct"]

    render.image_settings.file_format = settings.get("output_format") or "PNG"
    render.use_file_extension = True
    render.use_overwrite = True
    render.use_placeholder = False

    device = "n/a"
    if render.engine == "CYCLES":
        backend, gpus = setup_cycles_device(scene)
        device = f"{backend} ({', '.join(gpus)})" if backend else "CPU"
    print(f"BLENDFARM engine={render.engine} device={device} "
          f"format={render.image_settings.file_format} "
          f"resolution={render.resolution_x}x{render.resolution_y}@{render.resolution_percentage}%")


main()
