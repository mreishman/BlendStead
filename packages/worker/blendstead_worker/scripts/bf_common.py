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


def setup_cycles_device(scene, allow_gpu=True, backends=None):
    """Use the first GPU backend that has a device; otherwise the CPU.

    Returns (backend or None, [gpu names]).
    """
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
    except KeyError:
        return None, []
    if allow_gpu:
        for backend in backends or GPU_BACKENDS:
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


IMAGE_FORMATS = ("PNG", "JPEG", "TIFF", "WEBP", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "BMP", "TARGA",
                 "TARGA_RAW", "JPEG2000", "CINEON", "DPX", "HDR", "IRIS")


def keep_scene_format(image_settings):
    """For "Scene's format": keep the file's own image settings, unless it saves a video."""
    media = getattr(image_settings, "media_type", "IMAGE")
    if media not in ("IMAGE", "MULTI_LAYER_IMAGE") or image_settings.file_format not in IMAGE_FORMATS:
        print(f"BLENDSTEAD scene saves {image_settings.file_format}, not an image sequence; using PNG")
        set_output_format(image_settings, "PNG")


def apply_image_options(image_settings, options):
    """Colour depth, colour mode, quality, compression, EXR codec: each only where the format has it."""
    for key, attr in (("color_depth", "color_depth"), ("color_mode", "color_mode"), ("quality", "quality"),
                      ("compression", "compression"), ("exr_codec", "exr_codec")):
        value = (options or {}).get(key)
        if value is None:
            continue
        try:
            setattr(image_settings, attr, value)
        except (TypeError, ValueError, AttributeError) as exc:
            print(f"BLENDSTEAD warning: {key}={value} does not apply to {image_settings.file_format}: {exc}")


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
