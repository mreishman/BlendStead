"""Runs inside Blender: describe the loaded scene as JSON.

    blender -b scene.blend --python inspect_scene.py -- --out result.json
"""

import json
import os
import sys

import bpy


def arg(name):
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    return argv[argv.index(name) + 1]


def samples(scene):
    engine = scene.render.engine
    if engine == "CYCLES":
        return scene.cycles.samples
    if engine.startswith("BLENDER_EEVEE") and hasattr(scene, "eevee"):
        return scene.eevee.taa_render_samples
    return None


def bundled_asset(path):
    """Assets that ship with Blender (e.g. the default scene's Grease Pencil brushes)."""
    return "datafiles/assets/" in bpy.path.abspath(path).replace("\\", "/").lower()


def file_problems():
    missing, absolute = [], []
    for path in sorted(set(bpy.utils.blend_paths(absolute=False, packed=False, local=False))):
        if bundled_asset(path):
            continue  # every Blender has them; not needed for rendering
        if not path.startswith("//"):
            absolute.append(path)
        if any(token in path for token in ("#", "<UDIM>", "<UVTILE>")):
            continue  # sequences and tiles are not single files
        if not os.path.exists(bpy.path.abspath(path)):
            missing.append(path)
    return missing, absolute


def uses_compositor(scene):
    if not scene.render.use_compositing:
        return False
    group = getattr(scene, "compositing_node_group", None)  # Blender 5.x
    if group is not None:
        return len(group.nodes) > 0
    tree = getattr(scene, "node_tree", None)  # Blender 4.x
    return bool(getattr(scene, "use_nodes", False) and tree and len(tree.nodes) > 0)


def output_format(scene):
    s = scene.render.image_settings
    if getattr(s, "media_type", "") == "MULTI_LAYER_IMAGE":
        return "OPEN_EXR_MULTILAYER"
    return s.file_format


def details(scene):
    r = scene.render
    return {
        "name": scene.name,
        "engine": r.engine,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_step": scene.frame_step,
        "frame_current": scene.frame_current,
        "fps": r.fps / r.fps_base,
        "resolution_x": r.resolution_x,
        "resolution_y": r.resolution_y,
        "resolution_percentage": r.resolution_percentage,
        "samples": samples(scene),
        "output_format": output_format(scene),
        "camera": scene.camera.name if scene.camera else None,
        "uses_compositor": uses_compositor(scene),
    }


scene = bpy.context.scene
render = scene.render
missing, absolute = file_problems()
result = {
    "blender_version": bpy.app.version_string,
    "scene": scene.name,
    "scenes": [s.name for s in bpy.data.scenes],
    "engine": render.engine,
    "frame_start": scene.frame_start,
    "frame_end": scene.frame_end,
    "frame_step": scene.frame_step,
    "fps": render.fps / render.fps_base,
    "resolution_x": render.resolution_x,
    "resolution_y": render.resolution_y,
    "resolution_percentage": render.resolution_percentage,
    "samples": samples(scene),
    "output_format": output_format(scene),
    "camera": scene.camera.name if scene.camera else None,
    "view_layers": [vl.name for vl in scene.view_layers if vl.use],
    "missing_files": missing,
    "absolute_paths": absolute,
    "frame_current": scene.frame_current,
    "uses_compositor": uses_compositor(scene),
    "scene_details": [details(s) for s in bpy.data.scenes],
}
with open(arg("--out"), "w", encoding="utf-8") as f:
    json.dump(result, f, indent=2)
print("BLENDSTEAD inspection written")
