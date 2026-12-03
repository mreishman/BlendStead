"""Runs inside Blender: turn rendered frames into an H.264 MP4 with the sequencer.

    blender -b --factory-startup --python encode_video.py -- --spec video.json --out video.mp4

video.json: {"frames": [paths in order], "fps": 24.0}
Tested on Blender 5.3 (sequence_editor.strips, image_settings.media_type);
falls back to the 4.x names (sequences, file_format only).
"""

import glob
import json
import os
import shutil
import sys

import bpy


def arg(name):
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    return argv[argv.index(name) + 1]


def main():
    with open(arg("--spec"), encoding="utf-8") as f:
        spec = json.load(f)
    frames = spec["frames"]
    out = arg("--out")
    folder = os.path.dirname(frames[0])
    if any(os.path.dirname(p) != folder for p in frames):
        raise SystemExit("all frames must be in one folder")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    editor = scene.sequence_editor_create()
    strips = editor.strips if hasattr(editor, "strips") else editor.sequences
    strip = strips.new_image(name="frames", filepath=frames[0], channel=1, frame_start=1)
    for path in frames[1:]:
        strip.elements.append(os.path.basename(path))

    first = bpy.data.images.load(frames[0])
    width, height = first.size
    render = scene.render
    # H.264 needs even dimensions; drop a pixel row/column if necessary.
    render.resolution_x, render.resolution_y = width - width % 2, height - height % 2
    render.resolution_percentage = 100
    scene.frame_start, scene.frame_end = 1, len(frames)
    fps = float(spec.get("fps") or 24.0)
    render.fps = max(1, round(fps))
    render.fps_base = render.fps / fps
    # Frames are already display-ready (colour managed when rendered): pass them through.
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    render.use_sequencer = True
    render.use_compositing = False

    settings = render.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = "VIDEO"
    settings.file_format = "FFMPEG"
    ff = render.ffmpeg
    ff.format = "MPEG4"
    ff.codec = "H264"
    ff.constant_rate_factor = "HIGH"
    ff.ffmpeg_preset = "GOOD"
    ff.audio_codec = "NONE"

    stem = os.path.join(os.path.dirname(out), "encoded_")
    render.filepath = stem
    bpy.ops.render.render(animation=True)
    produced = sorted(glob.glob(stem + "*.mp4"))
    if not produced:
        raise SystemExit("Blender wrote no video")
    shutil.move(produced[-1], out)
    print(f"BLENDSTEAD encoded {len(frames)} frames at {fps:g} fps into {render.resolution_x}x{render.resolution_y} MP4")


main()
