"""BlendStead Submitter: send the open scene to a BlendStead render farm and get the frames back.

Render Properties > BlendStead, or File > Submit to BlendStead.
"""

from __future__ import annotations

import os
import time
import urllib.parse

import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, PointerProperty, StringProperty

from . import farm, jobs, packing
from .jobs import FINISHED, STATE, FarmSettings, SubmitSpec

ADDON_ID = __package__
FORMATS = ("PNG", "JPEG", "TIFF", "WEBP", "OPEN_EXR", "OPEN_EXR_MULTILAYER")
FORMAT_NAMES = {"PNG": "PNG", "JPEG": "JPEG", "TIFF": "TIFF", "WEBP": "WebP", "OPEN_EXR": "OpenEXR",
                "OPEN_EXR_MULTILAYER": "OpenEXR Multilayer"}
# Blender 5.0 evaluates property annotations in a separate namespace.
FORMAT_ITEMS = [(fmt, FORMAT_NAMES[fmt], "") for fmt in FORMATS]
DEPTHS = {"PNG": ("8", "16"), "TIFF": ("8", "16"), "OPEN_EXR": ("16", "32"), "OPEN_EXR_MULTILAYER": ("16", "32")}


# --------------------------------------------------------------------------- settings


def prefs(context=None):
    context = context or bpy.context
    addon = context.preferences.addons.get(ADDON_ID)
    return addon.preferences if addon else None


def farm_settings(context=None) -> FarmSettings:
    p = prefs(context)
    if p is None:  # run as a plain module (tests): fall back to the environment
        return FarmSettings(os.environ.get("BLENDSTEAD_URL", ""), os.environ.get("BLENDSTEAD_TOKEN", ""),
                            os.environ.get("BLENDSTEAD_CERT_SHA256", ""))
    return FarmSettings(p.url, p.token, p.cert_sha256)


def online_problem(url: str) -> str | None:
    """Blender's "Allow Online Access" covers the internet; a coordinator on the LAN is fine."""
    if getattr(bpy.app, "online_access", True):
        return None
    host = urllib.parse.urlparse(url if "://" in url else "http://" + url).hostname or ""
    if farm.is_local_address(host):
        return None
    return ("Online access is off (Preferences > System > Network) and the coordinator "
            f"{host} is not on the local network")


class BlendSteadPreferences(bpy.types.AddonPreferences):
    bl_idname = ADDON_ID

    url: StringProperty(name="Coordinator", description="e.g. http://192.168.1.10:8420; Find looks on the LAN",
                        default="")
    token: StringProperty(name="Farm token", subtype="PASSWORD",
                          description="From the coordinator: blendstead-coordinator --show-token")
    cert_sha256: StringProperty(
        name="Certificate fingerprint",
        description="For an HTTPS coordinator with its own certificate: the SHA-256 it prints "
                    "(blendstead-coordinator --show-cert). Find fills it in",
    )
    save_before_submit: BoolProperty(name="Save the file before submitting", default=True)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        row = layout.row(align=True)
        row.prop(self, "url")
        row.operator("blendstead.find", text="Find", icon="VIEWZOOM")
        layout.prop(self, "token")
        if self.url.startswith("https"):
            layout.prop(self, "cert_sha256")
        layout.prop(self, "save_before_submit")
        row = layout.row()
        row.operator("blendstead.check", icon="FILE_REFRESH")
        if STATE.farm_status:
            row.label(text=STATE.farm_status)


class BlendSteadSceneSettings(bpy.types.PropertyGroup):
    method: EnumProperty(
        name="Package",
        items=[
            ("PACK", "Pack into .blend", "Pack images, sounds, fonts and linked libraries into a copy of the file"),
            ("ZIP", "Zip project folder", "Send the .blend with every file it uses from its folder "
                                          "(needed for bakes, caches, volumes and image sequences)"),
        ],
        default="PACK",
    )
    mode: EnumProperty(
        name="Render",
        items=[
            ("ANIMATION", "Animation", "Render a frame range; frames are shared out between workers"),
            ("STILL", "Still in tiles", "Split the current frame into tiles rendered on several workers (Cycles)"),
        ],
        default="ANIMATION",
    )
    use_scene_range: BoolProperty(name="Scene frame range", default=True)
    frame_start: IntProperty(name="Start", default=1)
    frame_end: IntProperty(name="End", default=250)
    frame_step: IntProperty(name="Step", default=1, min=1)
    chunk_auto: BoolProperty(name="Automatic chunks", default=True,
                             description="Let the farm size chunks from measured render times")
    chunk_size: IntProperty(name="Frames per chunk", default=5, min=1, max=10000)
    tile_rows: IntProperty(name="Rows", default=4, min=1, max=16)
    tile_cols: IntProperty(name="Columns", default=4, min=1, max=16)
    scenes: EnumProperty(
        name="Scenes",
        items=[
            ("CURRENT", "This scene", "Render only the scene you are looking at"),
            ("ALL", "All scenes", "Render every scene with a camera; each keeps its own frame range"),
            ("CHOSEN", "Chosen scenes", "Tick the scenes to render"),
        ],
        default="CURRENT",
    )
    include: BoolProperty(name="Render on the farm", default=True,
                          description="Include this scene when submitting chosen scenes")
    output_format: EnumProperty(
        name="Format",
        items=FORMAT_ITEMS
        + [("SCENE", "Scene's format", "Use the format set in each scene's Output Properties")],
        default="PNG",
    )
    color_depth: EnumProperty(
        name="Color Depth",
        items=[("DEFAULT", "Default", ""), ("8", "8", "8 bits per channel"), ("16", "16", "16 bits (half float for EXR)"),
               ("32", "32", "32-bit float (EXR)")],
        default="DEFAULT",
    )
    color_mode: EnumProperty(
        name="Color",
        items=[("DEFAULT", "Default", ""), ("BW", "BW", ""), ("RGB", "RGB", ""), ("RGBA", "RGBA", "")],
        default="DEFAULT",
    )
    quality: IntProperty(name="Quality", default=90, min=0, max=100, subtype="PERCENTAGE")
    compression: IntProperty(name="Compression", default=15, min=0, max=100, subtype="PERCENTAGE")
    exr_codec: EnumProperty(
        name="Codec",
        items=[("DEFAULT", "Default", "")] + [(c, c, "") for c in ("ZIP", "PIZ", "DWAA", "DWAB", "ZIPS", "RLE",
                                                                    "PXR24", "B44", "B44A", "NONE")],
        default="DEFAULT",
    )
    copy: EnumProperty(
        name="Copy Frames",
        items=[("FARM", "Farm's setting", "Copy if the farm copies every job by default"),
               ("YES", "Copy", "Also copy finished frames to the farm's copy folder (e.g. a NAS)"),
               ("NO", "Don't copy", "")],
        default="FARM",
    )
    copy_subfolder: StringProperty(name="Folder", default="",
                                   description="Folder inside the farm's copy folder (empty: the job name)")
    make_video: BoolProperty(name="Also make an MP4", default=False,
                             description="After the last frame, turn the frames into an H.264 video")
    cycles_device: StringProperty(name="Cycles device", default="AUTO",
                                  description="AUTO, CPU, GPU or comma-separated OPTIX, CUDA, HIP, METAL, ONEAPI")
    worker_os: EnumProperty(name="Worker OS", items=[
        ("any", "Any OS", "Use any eligible worker"),
        ("windows", "Windows only", "Render on Windows workers"),
        ("macos", "macOS only", "Render on macOS workers"),
        ("linux", "Linux only", "Render on Linux workers"),
    ], default="any")
    priority: IntProperty(name="Priority", default=0, min=-100, max=100)
    use_this_blender: BoolProperty(
        name="Render with this Blender version", default=True,
        description="Workers download and use the same Blender version as this one "
                    "(off: the newest release of the series the file was saved with)",
    )
    allow_scripts: BoolProperty(name="Allow Python scripts", default=False,
                                description="Run scripts saved in the file, e.g. for drivers and rigs")
    allow_missing: BoolProperty(name="Submit with missing files", default=False)
    job_id: StringProperty(name="Job", default="")
    job_name: StringProperty(default="")
    last_download: StringProperty(default="")


def scene_format(scene) -> str:
    s = scene.render.image_settings
    if getattr(s, "media_type", "") == "MULTI_LAYER_IMAGE" or s.file_format == "OPEN_EXR_MULTILAYER":
        return "OPEN_EXR_MULTILAYER"
    return s.file_format if s.file_format in FORMATS else "PNG"


def this_blender_version() -> str:
    return "{}.{}.{}".format(*bpy.app.version)


def chosen_scenes(scene) -> list[str]:
    """Names of the scenes to render, in the file's order."""
    bf = scene.blendstead
    if bf.scenes == "ALL":
        return [s.name for s in bpy.data.scenes if s.camera]
    if bf.scenes == "CHOSEN":
        return [s.name for s in bpy.data.scenes if s.blendstead.include]
    return [scene.name]


def image_options(bf) -> dict:
    fmt = bf.output_format
    out = {}
    if bf.color_depth != "DEFAULT" and bf.color_depth in DEPTHS.get(fmt, ()):
        out["color_depth"] = bf.color_depth
    if bf.color_mode != "DEFAULT" and not (fmt == "JPEG" and bf.color_mode == "RGBA"):
        out["color_mode"] = bf.color_mode
    if fmt in ("JPEG", "WEBP"):
        out["quality"] = bf.quality
    if fmt == "PNG" and bf.compression != 15:
        out["compression"] = bf.compression
    if fmt.startswith("OPEN_EXR") and bf.exr_codec != "DEFAULT":
        out["exr_codec"] = bf.exr_codec
    return out


def job_request(scene) -> dict:
    bf = scene.blendstead
    names = chosen_scenes(scene)
    base = bpy.path.display_name_from_filepath(bpy.data.filepath)
    job = {
        "name": f"{base} / {names[0]}" if len(names) == 1 else f"{base} / {len(names)} scenes",
        "output_format": bf.output_format,
        "cycles_device": bf.cycles_device,
        "worker_os": bf.worker_os,
        "priority": bf.priority,
        "allow_scripts": bf.allow_scripts,
        "scenes": names,
    }
    if image := image_options(bf):
        job["image"] = image
    if bf.copy != "FARM":
        job["copy_frames"] = bf.copy == "YES"
    if bf.copy != "NO" and bf.copy_subfolder.strip():
        job["copy_subfolder"] = bf.copy_subfolder.strip()
    if bf.use_this_blender and bpy.app.version_cycle == "release":
        job["blender_version"] = this_blender_version()
    if bf.mode == "STILL":
        job.update(tiles=f"{bf.tile_rows}x{bf.tile_cols}", frame=scene.frame_current)
        return job
    if bf.use_scene_range:
        if len(names) == 1:  # several scenes: each keeps its own range
            own = bpy.data.scenes[names[0]]
            job.update(frame_start=own.frame_start, frame_end=own.frame_end, frame_step=own.frame_step)
    else:
        job.update(frame_start=bf.frame_start, frame_end=bf.frame_end, frame_step=bf.frame_step)
    if not bf.chunk_auto:
        job["chunk_size"] = bf.chunk_size
    job["make_video"] = bf.make_video
    return job


# --------------------------------------------------------------------------- operators


class BLENDSTEAD_OT_find(bpy.types.Operator):
    bl_idname = "blendstead.find"
    bl_label = "Find Coordinator"
    bl_description = "Look for a BlendStead coordinator on the local network"

    def execute(self, context):
        found = farm.find_coordinator()
        if not found:
            self.report({"WARNING"}, "No coordinator answered on the local network; enter its address")
            return {"CANCELLED"}
        p = prefs(context)
        if p is not None:
            p.url, p.cert_sha256 = found
        self.report({"INFO"}, f"Found {found[0]}")
        jobs.check_farm(farm_settings(context))
        return {"FINISHED"}


class BLENDSTEAD_OT_check(bpy.types.Operator):
    bl_idname = "blendstead.check"
    bl_label = "Test Connection"
    bl_description = "Check the coordinator address and token"

    def execute(self, context):
        jobs.check_farm(farm_settings(context))
        return {"FINISHED"}


class BLENDSTEAD_OT_submit(bpy.types.Operator):
    bl_idname = "blendstead.submit"
    bl_label = "Submit to BlendStead"
    bl_description = "Package the scene, upload it and start rendering on the farm"

    @classmethod
    def poll(cls, context):
        if STATE.busy():
            cls.poll_message_set("A submit or download is still running")
            return False
        return True

    def execute(self, context):
        scene = context.scene
        bf = scene.blendstead
        settings = farm_settings(context)
        if problem := online_problem(settings.url):
            self.report({"ERROR"}, problem)
            return {"CANCELLED"}
        if not settings.url or not settings.token:
            self.report({"ERROR"}, "Set the coordinator and farm token in the BlendStead add-on preferences")
            return {"CANCELLED"}
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the file first, so the farm knows where its files are")
            return {"CANCELLED"}
        p = prefs(context)
        if bpy.data.is_dirty:
            if p is None or p.save_before_submit:
                bpy.ops.wm.save_mainfile()
            else:
                self.report({"WARNING"}, "Submitting the last saved version; unsaved changes are not included")
        if bf.mode == "STILL" and scene.render.engine != "CYCLES":
            self.report({"ERROR"}, "Tiled stills need Cycles; render an animation of one frame instead")
            return {"CANCELLED"}
        names = chosen_scenes(scene)
        if not names:
            self.report({"ERROR"}, "Choose at least one scene to render")
            return {"CANCELLED"}
        if bf.mode == "STILL" and len(names) > 1:
            self.report({"ERROR"}, "A tiled still renders one scene; choose 'This scene'")
            return {"CANCELLED"}
        if no_camera := [n for n in names if bpy.data.scenes[n].camera is None]:
            self.report({"ERROR"}, f"Scene {no_camera[0]!r} has no camera, so it cannot be rendered")
            return {"CANCELLED"}

        spec = SubmitSpec(farm=settings, scene=scene.name, method=bf.method, blend_path=bpy.data.filepath,
                          blender=bpy.app.binary_path, job=job_request(scene), allow_missing=bf.allow_missing)
        if bf.method == "ZIP":
            deps = bpy.utils.blend_paths(absolute=True, packed=False, local=False)
            files, outside, missing = packing.plan_zip(bpy.data.filepath, deps)
            if outside:
                self.report({"ERROR"}, f"{len(outside)} file(s) are outside the .blend's folder, e.g. "
                                       f"{outside[0]}. Move them into it, or use 'Pack into .blend'")
                return {"CANCELLED"}
            if missing:
                spec.warnings.append(f"{len(missing)} file(s) are missing here too, e.g. {missing[0]}")
            spec.zip_files, spec.main_blend = files, os.path.basename(bpy.data.filepath)
        jobs.start_submit(spec)
        return {"FINISHED"}


class BLENDSTEAD_OT_stop(bpy.types.Operator):
    bl_idname = "blendstead.stop"
    bl_label = "Stop"
    bl_description = "Stop the upload (a job already rendering is not affected)"

    def execute(self, context):
        if STATE.activity:
            STATE.activity.cancelled = True
        return {"FINISHED"}


class BLENDSTEAD_OT_job_action(bpy.types.Operator):
    bl_idname = "blendstead.job_action"
    bl_label = "Job Action"
    action: EnumProperty(items=[(a, a.replace("-", " ").title(), "") for a in
                                ("pause", "resume", "cancel", "retry-failed")])

    @classmethod
    def description(cls, context, properties):
        return {"pause": "No new chunks start; running ones finish", "resume": "Continue rendering",
                "cancel": "Stop the job on every worker", "retry-failed": "Render failed chunks again"
                }[properties.action]

    def execute(self, context):
        if job_id := context.scene.blendstead.job_id:
            jobs.control(farm_settings(context), job_id, self.action)
            jobs.refresh_now(job_id)
        return {"FINISHED"}


class BLENDSTEAD_OT_open_dashboard(bpy.types.Operator):
    bl_idname = "blendstead.open_dashboard"
    bl_label = "Open in Dashboard"
    bl_description = "Show the job in the farm's web dashboard"

    def execute(self, context):
        url = farm_settings(context).url.rstrip("/")
        if job_id := context.scene.blendstead.job_id:
            url += f"/jobs/{job_id}"
        bpy.ops.wm.url_open(url=url)
        return {"FINISHED"}


class BLENDSTEAD_OT_download(bpy.types.Operator):
    bl_idname = "blendstead.download"
    bl_label = "Download Results"
    bl_description = "Download the rendered frames (and video) into a folder"

    directory: StringProperty(subtype="DIR_PATH")
    filter_folder: BoolProperty(default=True, options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return bool(context.scene.blendstead.job_id) and not STATE.busy()

    def invoke(self, context, event):
        bf = context.scene.blendstead
        name = bpy.path.clean_name(bf.job_name or bf.job_id[:8])
        base = bpy.path.abspath("//") if bpy.data.filepath else os.path.expanduser("~")
        self.directory = os.path.join(base, "farm_renders", name) + os.sep
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        bf = context.scene.blendstead
        dest = bpy.path.abspath(self.directory)
        bf.last_download = dest
        jobs.start_download(farm_settings(context), bf.job_id, dest)
        return {"FINISHED"}


class BLENDSTEAD_OT_open_folder(bpy.types.Operator):
    bl_idname = "blendstead.open_folder"
    bl_label = "Open Folder"
    bl_description = "Open the folder the results were saved to"

    def execute(self, context):
        bpy.ops.wm.path_open(filepath=context.scene.blendstead.last_download)
        return {"FINISHED"}


class BLENDSTEAD_OT_forget(bpy.types.Operator):
    bl_idname = "blendstead.forget"
    bl_label = "Clear"
    bl_description = "Stop showing this job here (it stays on the farm)"

    def execute(self, context):
        bf = context.scene.blendstead
        bf.job_id = bf.job_name = ""
        if STATE.activity and STATE.activity.finished:
            STATE.activity = None
        return {"FINISHED"}


# --------------------------------------------------------------------------- panel


def job_line(job: dict) -> tuple[str, float]:
    status = job.get("status", "?")
    if job.get("mode") == "tiled":
        total = job.get("tile_rows", 0) * job.get("tile_cols", 0)
        amount = f"{job.get('tiles_done', 0)} of {total} tiles"
    else:
        amount = f"{job.get('frames_done', 0)} of {job.get('frames_total', 0)} frames"
    words = {"queued": "Waiting for a worker", "running": "Rendering", "paused": "Paused", "done": "Done",
             "failed": "Failed", "cancelled": "Cancelled"}
    return f"{words.get(status, status.title())}: {amount}", float(job.get("progress") or 0.0)


def note(layout, text: str, icon: str = "NONE") -> None:
    """A line of text in the value column of a property-split layout."""
    split = layout.split(factor=0.4)
    split.label(text="")
    split.label(text=text, icon=icon)


def draw_settings(layout, scene):
    bf = scene.blendstead
    layout.use_property_split = True
    layout.use_property_decorate = False
    layout.prop(bf, "method")
    layout.prop(bf, "mode")
    if len(bpy.data.scenes) > 1 and bf.mode == "ANIMATION":
        layout.prop(bf, "scenes")
        if bf.scenes == "CHOSEN":
            box = layout.column(heading="Render", align=True)
            for s in bpy.data.scenes:
                row = box.row()
                row.enabled = s.camera is not None
                row.prop(s.blendstead, "include", text=f"{s.name}  ({s.frame_start}-{s.frame_end})"
                         + ("" if s.camera else ", no camera"))
    col = layout.column()
    if bf.mode == "STILL":
        row = col.row(align=True)
        row.prop(bf, "tile_rows")
        row.prop(bf, "tile_cols")
        note(col, f"Frame {scene.frame_current}, {bf.tile_rows * bf.tile_cols} tiles")
        if scene.render.engine != "CYCLES":
            note(col, "Tiles need Cycles", "ERROR")
    else:
        step = f", every {scene.frame_step}" if scene.frame_step > 1 else ""
        several = len(chosen_scenes(scene)) > 1
        col.prop(bf, "use_scene_range", text="Each scene's own range" if several
                 else f"Scene range ({scene.frame_start}-{scene.frame_end}{step})")
        if not bf.use_scene_range:
            sub = col.column(align=True)
            sub.prop(bf, "frame_start")
            sub.prop(bf, "frame_end")
            sub.prop(bf, "frame_step")
        col.prop(bf, "chunk_auto")
        if not bf.chunk_auto:
            col.prop(bf, "chunk_size")
        col.prop(bf, "make_video")
    layout.prop(bf, "output_format")
    fmt = bf.output_format
    if fmt in DEPTHS:
        layout.prop(bf, "color_depth")
    if fmt != "SCENE":
        layout.prop(bf, "color_mode")
    if fmt in ("JPEG", "WEBP"):
        layout.prop(bf, "quality")
    if fmt == "PNG":
        layout.prop(bf, "compression")
    if fmt.startswith("OPEN_EXR"):
        layout.prop(bf, "exr_codec")
    if bf.make_video and bf.mode == "ANIMATION":
        shown = scene_format(scene) if fmt == "SCENE" else fmt
        if shown.startswith("OPEN_EXR"):
            note(layout, "An MP4 needs PNG, JPEG, TIFF or WebP frames", "ERROR")


class BLENDSTEAD_PT_main(bpy.types.Panel):
    bl_label = "BlendStead"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "render"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        STATE.drawn_at = time.monotonic()
        layout = self.layout
        scene = context.scene
        bf = scene.blendstead
        settings = farm_settings(context)
        if not settings.url or not settings.token:
            box = layout.box()
            box.label(text="Connect to your farm first", icon="INFO")
            box.operator("preferences.addon_show", text="Open BlendStead Preferences").module = ADDON_ID
            return

        draw_settings(layout, scene)
        row = layout.row()
        row.scale_y = 1.4
        row.operator("blendstead.submit", icon="RENDER_ANIMATION" if bf.mode == "ANIMATION" else "RENDER_STILL")

        activity = STATE.activity
        if activity:
            box = layout.box()
            if activity.error:
                box.label(text=("Download" if activity.kind == "download" else "Submit") + " failed", icon="ERROR")
                for line in wrap(activity.error, 60):
                    box.label(text=line)
            elif activity.busy:
                if activity.progress is not None:
                    box.progress(factor=activity.progress, type="BAR", text=f"{activity.stage} {activity.progress:.0%}")
                else:
                    box.label(text=activity.stage + "...", icon="SORTTIME")
                box.operator("blendstead.stop", icon="CANCEL")
            elif activity.kind == "download":
                row = box.row()
                row.label(text=activity.stage, icon="CHECKMARK")
                row.operator("blendstead.open_folder", text="", icon="FILE_FOLDER")
            for w in activity.warnings:
                for i, line in enumerate(wrap(w, 60)):
                    box.label(text=line, icon="ERROR" if i == 0 else "BLANK1")

        if bf.job_id:
            box = layout.box()
            header = box.row()
            header.label(text=bf.job_name or bf.job_id[:8], icon="RENDERLAYERS")
            header.operator("blendstead.forget", text="", icon="X", emboss=False)
            job = STATE.jobs.get(bf.job_id)
            if error := STATE.job_errors.get(bf.job_id):
                box.label(text=error[:80], icon="ERROR")
            if job:
                text, factor = job_line(job)
                box.progress(factor=factor, type="BAR", text=text)
                if job.get("error"):
                    for line in wrap(job["error"], 60)[:3]:
                        box.label(text=line)
                row = box.row(align=True)
                status = job.get("status")
                if status in ("queued", "running"):
                    row.operator("blendstead.job_action", text="Pause", icon="PAUSE").action = "pause"
                if status == "paused":
                    row.operator("blendstead.job_action", text="Resume", icon="PLAY").action = "resume"
                if status in ("queued", "running", "paused"):
                    row.operator("blendstead.job_action", text="Cancel", icon="CANCEL").action = "cancel"
                tasks = job.get("tasks") or {}
                if tasks.get("failed") or tasks.get("cancelled"):
                    row.operator("blendstead.job_action", text="Retry Failed", icon="FILE_REFRESH").action = "retry-failed"
            else:
                box.label(text="Fetching status...", icon="SORTTIME")
            row = box.row(align=True)
            row.operator("blendstead.open_dashboard", icon="URL")
            sub = row.row(align=True)
            sub.enabled = bool(job and (job.get("frames_done") or job.get("status") == "done"))
            sub.operator("blendstead.download", text="Download...", icon="IMPORT")


class BLENDSTEAD_PT_options(bpy.types.Panel):
    bl_label = "Options"
    bl_parent_id = "BLENDSTEAD_PT_main"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "render"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        bf = context.scene.blendstead
        layout.prop(bf, "cycles_device")
        layout.prop(bf, "worker_os")
        layout.prop(bf, "priority")
        col = layout.column(heading="Blender")
        col.prop(bf, "use_this_blender", text=f"Use {this_blender_version()}")
        layout.prop(bf, "allow_scripts")
        layout.prop(bf, "allow_missing")
        copy = STATE.copy
        if copy is None:
            jobs.check_farm(farm_settings(context))
            STATE.copy = {}
        elif copy.get("folder"):
            layout.prop(bf, "copy")
            note(layout, f"to {copy['folder']}" + (" (on by default)" if copy.get("by_default") else ""))
            if bf.copy == "YES" or (bf.copy == "FARM" and copy.get("by_default")):
                layout.prop(bf, "copy_subfolder")
        else:
            note(layout, "Copying frames to a folder: set one on the farm's Storage page")


def wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width) or [""]


def menu_entry(self, context):
    self.layout.separator()
    self.layout.operator("blendstead.submit", icon="NETWORK_DRIVE")


# --------------------------------------------------------------------------- timer


_seen = {"version": -1, "applied": None}


def tick() -> float:
    """Main thread: apply finished submits, poll visible jobs, redraw when something changed."""
    activity = STATE.activity
    if activity and activity.finished and activity.job and _seen["applied"] is not activity:
        _seen["applied"] = activity
        scene = bpy.data.scenes.get(activity.scene)
        if scene is not None:
            scene.blendstead.job_id = activity.job["id"]
            scene.blendstead.job_name = activity.job.get("name", "")
    if time.monotonic() - STATE.drawn_at < 10:  # the panel is on screen
        settings = None
        for scene in bpy.data.scenes:
            if job_id := scene.blendstead.job_id:
                settings = settings or farm_settings()
                if settings.url and settings.token:
                    jobs.poll(settings, job_id)
    if STATE.version != _seen["version"]:
        _seen["version"] = STATE.version
        for window in getattr(bpy.context.window_manager, "windows", []):
            for area in window.screen.areas:
                if area.type in ("PROPERTIES", "PREFERENCES"):
                    area.tag_redraw()
    return 1.0


classes = (
    BlendSteadPreferences,
    BlendSteadSceneSettings,
    BLENDSTEAD_OT_find,
    BLENDSTEAD_OT_check,
    BLENDSTEAD_OT_submit,
    BLENDSTEAD_OT_stop,
    BLENDSTEAD_OT_job_action,
    BLENDSTEAD_OT_open_dashboard,
    BLENDSTEAD_OT_download,
    BLENDSTEAD_OT_open_folder,
    BLENDSTEAD_OT_forget,
    BLENDSTEAD_PT_main,
    BLENDSTEAD_PT_options,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.blendstead = PointerProperty(type=BlendSteadSceneSettings)
    bpy.types.TOPBAR_MT_file.append(menu_entry)
    bpy.types.TOPBAR_MT_render.append(menu_entry)
    bpy.app.timers.register(tick, first_interval=1.0, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    bpy.types.TOPBAR_MT_render.remove(menu_entry)
    bpy.types.TOPBAR_MT_file.remove(menu_entry)
    del bpy.types.Scene.blendstead
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
