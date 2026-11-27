"""Runs inside Blender before rendering: apply job settings and choose the device.

    blender -b scene.blend --python task_setup.py -o ... -f ... -- --settings settings.json
"""

import json
import sys

import bpy

ENGINE_IDS = {
    "CYCLES": ["CYCLES"],
    # Blender 4.2-4.x calls it BLENDER_EEVEE_NEXT; earlier and later versions BLENDER_EEVEE.
    "EEVEE": ["BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"],
    "WORKBENCH": ["BLENDER_WORKBENCH"],
}
GPU_BACKENDS = ["OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"]


def arg(name):
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    return argv[argv.index(name) + 1]


def set_engine(scene, engine):
    for candidate in ENGINE_IDS[engine]:
        try:
            scene.render.engine = candidate
            return
        except TypeError:
            continue
    raise RuntimeError(f"this Blender has no {engine} engine")


def setup_cycles_device(scene):
    """Use the first GPU backend that has a device; otherwise the CPU."""
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
    except KeyError:
        return "CPU"
    for backend in GPU_BACKENDS:
        try:
            prefs.compute_device_type = backend
        except TypeError:
            continue  # backend not built into this Blender
        if hasattr(prefs, "refresh_devices"):
            prefs.refresh_devices()
        else:
            prefs.get_devices()
        gpus = [d for d in prefs.devices if d.type == backend]
        if gpus:
            for device in prefs.devices:
                device.use = device.type == backend
            scene.cycles.device = "GPU"
            return f"{backend} ({', '.join(d.name for d in gpus)})"
    prefs.compute_device_type = "NONE"
    scene.cycles.device = "CPU"
    return "CPU"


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

    device = setup_cycles_device(scene) if render.engine == "CYCLES" else "n/a"
    print(f"BLENDFARM engine={render.engine} device={device} "
          f"format={render.image_settings.file_format} "
          f"resolution={render.resolution_x}x{render.resolution_y}@{render.resolution_percentage}%")


main()
