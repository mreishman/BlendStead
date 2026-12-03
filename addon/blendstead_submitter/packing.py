"""Turn the open scene into something the farm can render on any machine.

Two ways:
- **Pack into .blend**: a second, background Blender opens the saved file, makes
  paths relative, packs images, sounds, fonts and linked libraries into it and
  saves a copy. The open file is not touched.
- **Zip project folder**: the .blend plus every file it uses, with paths relative
  to the .blend's folder. Needed for things that cannot be packed (simulation and
  geometry-node bakes, VDB volumes, Alembic and USD caches, image sequences).

``collect_dependencies`` needs bpy (main thread); the rest runs on a worker thread.
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import zipfile

PACK_SCRIPT = r'''
import bpy, json, sys

def bundled(path):
    return "datafiles/assets/" in bpy.path.abspath(path).replace("\\", "/").lower()

out, report = sys.argv[-2], sys.argv[-1]
bpy.ops.file.make_paths_relative()
for lib in bpy.data.libraries:  # Blender's own assets stay where every Blender has them
    if bundled(lib.filepath):
        lib.filepath = bpy.path.abspath(lib.filepath)
for op in (bpy.ops.file.pack_libraries, bpy.ops.file.pack_all):
    try:
        op()
    except Exception as exc:
        print("BLENDSTEAD pack warning:", exc)
bpy.ops.wm.save_as_mainfile(filepath=out, copy=True, compress=True, relative_remap=True)
left = sorted(p for p in bpy.utils.blend_paths(absolute=True, packed=False, local=False) if p and not bundled(p))
with open(report, "w", encoding="utf-8") as f:
    json.dump({"external": left}, f)
'''


class PackError(Exception):
    pass


def pack_blend(blender: str, source: str, out_path: str, timeout_s: float = 1800) -> list[str]:
    """Write a packed copy of ``source`` to ``out_path``; returns files that stayed external."""
    report = out_path + ".json"
    cmd = [blender, "-b", "--factory-startup", source, "--python-exit-code", "1",
           "--python-expr", PACK_SCRIPT, "--", out_path, report]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, creationflags=flags,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not os.path.isfile(out_path):
        tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-8:])
        raise PackError(f"packing failed (exit {proc.returncode}): {tail}")
    try:
        with open(report, encoding="utf-8") as f:
            external = json.load(f)["external"]
    except (OSError, ValueError, KeyError):
        external = []
    finally:
        if os.path.exists(report):
            os.remove(report)
    return external


# --------------------------------------------------------------------------- zip

_PATTERN = re.compile(r"<UDIM>|<UVTILE>|#+")


def _expand(path: str) -> list[str]:
    """One dependency path as real files: folders are walked, UDIM and # patterns globbed."""
    if os.path.isdir(path):
        return [os.path.join(root, f) for root, _d, files in os.walk(path) for f in files]
    if _PATTERN.search(path):
        return [p for p in glob.glob(_PATTERN.sub("*", glob.escape(path))) if os.path.isfile(p)]
    if os.path.isfile(path):
        return [path]
    # Sequences of numbered files given by their first frame ("frame_0001.png").
    head, _ = os.path.splitext(path)
    if re.search(r"\d+$", head):
        stem = re.sub(r"\d+$", "", head)
        return [p for p in glob.glob(glob.escape(stem) + "[0-9]*" + os.path.splitext(path)[1]) if os.path.isfile(p)]
    return []


def is_bundled_asset(path: str) -> bool:
    """Assets that ship with Blender (the default scene links Grease Pencil brushes from them)."""
    return "datafiles/assets/" in path.replace("\\", "/").lower()


def plan_zip(blend_path: str, dependencies: list[str]) -> tuple[dict[str, str], list[str], list[str]]:
    """Map files to their names inside the zip.

    Returns (files: zip name -> path, outside: files not under the .blend's folder,
    missing: dependency paths that match no file).
    """
    root = os.path.dirname(os.path.abspath(blend_path))
    files = {os.path.basename(blend_path): os.path.abspath(blend_path)}
    outside, missing = [], []
    for dep in dependencies:
        if not dep or is_bundled_asset(dep):
            continue
        found = _expand(os.path.abspath(dep))
        if not found:
            missing.append(dep)
        for path in found:
            path = os.path.abspath(path)
            try:
                rel = os.path.relpath(path, root)
            except ValueError:  # another drive on Windows
                rel = ".."
            if rel.startswith(".."):
                outside.append(path)
            else:
                files[rel.replace(os.sep, "/")] = path
    return files, sorted(set(outside)), sorted(set(missing))


def write_zip(files: dict[str, str], out_path: str, progress=None) -> None:
    total = sum(os.path.getsize(p) for p in files.values()) or 1
    done = 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as zf:
        for name, path in sorted(files.items()):
            # .blend files are usually compressed already; images and caches often are too.
            method = zipfile.ZIP_STORED if name.lower().endswith((".blend", ".png", ".jpg", ".exr", ".vdb", ".mp4", ".zip")) else zipfile.ZIP_DEFLATED
            zf.write(path, name, compress_type=method)
            done += os.path.getsize(path)
            if progress:
                progress(done / total)


def safe_extract(zip_path: str, dest: str) -> list[str]:
    """Extract a results zip, refusing names that would land outside ``dest``."""
    dest = os.path.abspath(dest)
    names = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            target = os.path.abspath(os.path.join(dest, info.filename))
            if os.path.isabs(info.filename) or not (target == dest or target.startswith(dest + os.sep)):
                raise PackError(f"unsafe name in results zip: {info.filename!r}")
            zf.extract(info, dest)
            names.append(info.filename)
    return names
