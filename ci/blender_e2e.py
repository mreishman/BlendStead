"""Exercise the real worker renderer and stitcher with a disposable Blender scene."""
import math
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from blendstead_coordinator.tiles import split
from blendstead_core.schemas import RenderSettings
from blendstead_worker.runner import BlenderExecutor


def check(blender: str, root: Path):
    scene = root / "fixture.blend"
    setup = f"""
import bpy
s = bpy.context.scene
s.render.resolution_x = s.render.resolution_y = 32
s.render.resolution_percentage = 100
s.cycles.use_denoising = False
s.cycles.use_adaptive_sampling = False
s.cycles.seed = 42
cube = bpy.data.objects['Cube']
for frame in range(1, 4):
    cube.location.x = (frame - 1) * .5
    cube.keyframe_insert(data_path='location', frame=frame)
bpy.ops.wm.save_as_mainfile(filepath={str(scene)!r})
"""
    subprocess.run([blender, "-b", "--factory-startup", "--python-exit-code", "1",
                    "--python-expr", setup], check=True, timeout=120)
    executor = BlenderExecutor()
    cancel = threading.Event()
    settings = RenderSettings(engine="CYCLES", cycles_device="CPU", samples=8, output_format="PNG")

    def render(name, frames, extra=None):
        out, _ = executor.render([blender], scene, root / name, frames, settings,
                                 cancel=cancel, on_progress=lambda _: None,
                                 on_saved=lambda _: None, extra=extra)
        return [out / f"frame_{frame:04}.png" for frame in frames]

    frames = render("animation", [1, 2, 3])
    images = [Image.open(path).convert("RGB") for path in frames]
    assert all(im.size == (32, 32) for im in images)
    assert len({im.tobytes() for im in images}) == 3, "missing motion"
    tiles = []
    for i, tile in enumerate(split(32, 32, 2, 2, margin=4)):
        data = tile.model_dump()
        path, = render(f"tile{i}", [1], {"tile": data})
        tiles.append(dict(data, path=str(path)))
    stitched = root / "stitched.png"
    executor.merge([blender], root, dict(width=32, height=32, tiles=tiles), stitched, cancel=cancel)
    result = Image.open(stitched).convert("RGB")
    assert result.size == images[0].size
    mse = sum(ImageStat.Stat(ImageChops.difference(images[0], result)).sum2) / (32 * 32 * 3)
    psnr = 10 * math.log10(255**2 / mse) if mse else math.inf
    print(f"Stitched vs full frame PSNR: {psnr:.2f} dB")
    assert psnr >= 35, "tile reconstruction differs from full render"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        check(sys.argv[1], Path(tmp).resolve())
