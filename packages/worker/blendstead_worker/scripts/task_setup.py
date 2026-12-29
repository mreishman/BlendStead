"""Runs inside Blender before rendering: apply job settings and choose the device.

    blender -b scene.blend --python task_setup.py -o ... -f ... -- --settings settings.json
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bpy  # noqa: E402
from bf_common import (  # noqa: E402
    apply_image_options,
    arg,
    keep_scene_format,
    set_engine,
    set_output_format,
    setup_cycles_device,
)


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

    tile = settings.get("tile")
    if tile:
        # Render only this tile (plus margin). The quarter-pixel nudge keeps
        # Blender's float border from rounding onto the neighbouring pixel.
        width, height = tile["width"], tile["height"]
        x0, y0, x1, y1 = tile["render_rect"]
        render.use_border = True
        render.use_crop_to_border = True
        render.border_min_x = (x0 + 0.25) / width
        render.border_max_x = min(1.0, (x1 + 0.25) / width)
        render.border_min_y = (y0 + 0.25) / height
        render.border_max_y = min(1.0, (y1 + 0.25) / height)
        # Compositor effects (glare, blur) are not pixel-local: they would seam.
        render.use_compositing = False
        if render.engine == "CYCLES":
            scene.cycles.use_animated_seed = False  # same noise pattern in every tile
        print(f"BLENDSTEAD tile r{tile['row']} c{tile['col']} pixels {x0},{y0}-{x1},{y1} of {width}x{height}")

    fmt = settings.get("output_format") or "PNG"
    if fmt == "SCENE":
        keep_scene_format(render.image_settings)
    else:
        set_output_format(render.image_settings, fmt)
    apply_image_options(render.image_settings, settings.get("image"))
    render.use_file_extension = True
    render.use_overwrite = True
    render.use_placeholder = False

    device = "n/a"
    if render.engine == "CYCLES":
        policy = settings.get("cycles_device", "AUTO")
        allowed = None if policy in ("AUTO", "CPU", "GPU") else policy.split(",")
        backend, gpus = setup_cycles_device(scene, allow_gpu=policy != "CPU", backends=allowed)
        if not backend and policy not in ("AUTO", "CPU"):
            raise RuntimeError(f"Required Cycles device unavailable: {policy}")
        device = f"{backend} ({', '.join(gpus)})" if backend else "CPU"
    print(f"BLENDSTEAD scene={scene.name!r} engine={render.engine} device={device} "
          f"format={render.image_settings.file_format} "
          f"resolution={render.resolution_x}x{render.resolution_y}@{render.resolution_percentage}%")


main()
