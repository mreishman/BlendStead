"""Shared by the scripts that run inside Blender (task_setup.py, probe.py)."""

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


def setup_cycles_device(scene, allow_gpu=True):
    """Use the first GPU backend that has a device; otherwise the CPU.

    Returns (backend or None, [gpu names]).
    """
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
    except KeyError:
        return None, []
    if allow_gpu:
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
                return backend, [d.name for d in gpus]
    prefs.compute_device_type = "NONE"
    scene.cycles.device = "CPU"
    return None, []


def set_output_format(image_settings, fmt):
    """Set the file format the same way on Blender 4.x and 5.x.

    Blender 5 picks multilayer EXR through media_type; once that is
    MULTI_LAYER_IMAGE, OPEN_EXR_MULTILAYER is the only file format allowed.
    """
    has_media_type = hasattr(image_settings, "media_type")
    if fmt == "OPEN_EXR_MULTILAYER":
        if has_media_type:
            image_settings.media_type = "MULTI_LAYER_IMAGE"
        if image_settings.file_format != "OPEN_EXR_MULTILAYER":
            image_settings.file_format = "OPEN_EXR_MULTILAYER"
        return
    if has_media_type:
        image_settings.media_type = "IMAGE"
    image_settings.file_format = fmt
