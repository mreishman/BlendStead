"""Load the built extension in a factory-startup Blender instance."""
import sys
import tempfile
import zipfile
from pathlib import Path

import bpy

with tempfile.TemporaryDirectory() as tmp:
    with zipfile.ZipFile(sys.argv[-1]) as archive:
        archive.extractall(Path(tmp) / "blendstead_submitter")
    sys.path.insert(0, tmp)
    import blendstead_submitter as addon

    addon.register()
    try:
        assert bpy.context.scene.blendstead.cycles_device == "AUTO"
    finally:
        addon.unregister()
    assert not hasattr(bpy.types.Scene, "blendstead")
    print("Extension registered and unregistered successfully")
