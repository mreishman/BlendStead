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
