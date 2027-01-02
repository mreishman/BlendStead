"""Pydantic models shared by the coordinator API and its clients."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, model_validator


def normalize_device(value: str) -> str:
    parts = [part.strip().upper() for part in value.split(",")]
    if len(parts) == 1 and parts[0] in ("AUTO", "CPU", "GPU"):
        return parts[0]
    if not set(parts) <= {"OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"}:
        raise ValueError("Use AUTO, CPU, GPU or comma-separated Cycles GPU backends")
    return ",".join(dict.fromkeys(parts))


CyclesDevice = Annotated[str, AfterValidator(normalize_device)]


WORKER_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

OSName = Literal["windows", "linux", "macos"]
JobOS = Literal["any", "windows", "linux", "macos"]
ArchName = Literal["x64", "arm64"]


class GpuInfo(BaseModel):
    name: str
    backend: str | None = None  # CUDA, OPTIX, HIP, METAL, ONEAPI
    memory_mb: int | None = None


class WorkerCapabilities(BaseModel):
    os: OSName
    arch: ArchName
    cpu: str
    cpu_cores: int = Field(ge=1)
    ram_gb: float = Field(ge=0)
    free_disk_gb: float = Field(ge=0)
    gpus: list[GpuInfo] = Field(default_factory=list)
    backends: list[str] = Field(default_factory=list)
    blender_versions: list[str] = Field(default_factory=list)
    # Filled by the capability probe: engines that rendered a test image.
    engines: list[str] = Field(default_factory=list)
    probed: bool = False
    projects: list[str] = Field(default_factory=list)  # sha256 of projects cached on the worker


class RegisterRequest(BaseModel):
    # A worker sends the id it was given before, so it keeps its identity across restarts.
    worker_id: str | None = Field(default=None, pattern=WORKER_ID_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    hostname: str = Field(min_length=1, max_length=255)
    agent_version: str
    capabilities: WorkerCapabilities


class RegisterResponse(BaseModel):
    worker_id: str
    heartbeat_interval_s: int


class WorkerCommand(StrEnum):
    DRAIN = "drain"
    SHUTDOWN = "shutdown"
    PURGE_CACHE = "purge-cache"
    CANCEL = "cancel"


class HeartbeatRequest(BaseModel):
    status: Literal["idle", "busy"] = "idle"
    task_id: str | None = None
    progress: float | None = Field(default=None, ge=0, le=1)
    free_disk_gb: float | None = Field(default=None, ge=0)
    blender_versions: list[str] | None = None
    probe: ProbeResult | None = None  # sent once after a capability probe
    projects: list[str] | None = None


class ProbeResult(BaseModel):
    blender_version: str
    engines: list[str]  # CYCLES, EEVEE, WORKBENCH that rendered a test image
    backends: list[str] = Field(default_factory=list)  # Cycles GPU backend used, e.g. OPTIX
    gpus: list[GpuInfo] = Field(default_factory=list)
    eevee_needs_xvfb: bool = False
    errors: dict[str, str] = Field(default_factory=dict)


class HeartbeatResponse(BaseModel):
    commands: list[WorkerCommand] = Field(default_factory=list)
    heartbeat_interval_s: int
    prefetch: list[str] = Field(default_factory=list)  # Blender versions to download now


class WorkerStatus(StrEnum):
    ONLINE = "online"
    BUSY = "busy"
    DRAINING = "draining"
    DISABLED = "disabled"
    OFFLINE = "offline"


class WorkerInfo(BaseModel):
    id: str
    name: str
    hostname: str
    agent_version: str
    status: WorkerStatus
    enabled: bool
    draining: bool
    capabilities: WorkerCapabilities
    current_task_id: str | None = None
    progress: float | None = None
    last_seen: datetime
    registered_at: datetime
    off_at: str | None = None  # turned off daily at this time (HH:MM, coordinator's clock)
    off_stop_now: bool = False


# 24-hour HH:MM, or empty to clear.
OFF_AT_PATTERN = r"^(([01][0-9]|2[0-3]):[0-5][0-9])?$"


class WorkerUpdate(BaseModel):
    enabled: bool | None = None
    draining: bool | None = None
    # Turn the worker off every day at this time; "" removes the schedule.
    off_at: str | None = Field(default=None, pattern=OFF_AT_PATTERN)
    # At that time: true stops a running chunk and requeues it, false lets it finish.
    off_stop_now: bool | None = None


class WorkerCommandRequest(BaseModel):
    command: WorkerCommand


# --------------------------------------------------------------------------- uploads

SHA256_PATTERN = r"^[0-9a-fA-F]{64}$"
TILES_PATTERN = r"^([1-9]|1[0-6])x([1-9]|1[0-6])$"
VERSION_PATTERN = r"^\d+\.\d+(\.\d+)?$"


class UploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=1)
    sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)


class UploadInfo(BaseModel):
    id: str
    filename: str
    size: int
    chunk_size: int
    chunk_count: int
    received: list[int]


class UploadComplete(BaseModel):
    # For zips with several .blend files: which one to render.
    main_blend: str | None = None


# --------------------------------------------------------------------------- projects


class ProjectStatus(StrEnum):
    INSPECTING = "inspecting"
    READY = "ready"
    INVALID = "invalid"


class SceneDetails(BaseModel):
    """One scene in the file, as the inspector saw it."""

    model_config = {"extra": "allow"}

    name: str
    engine: str
    frame_start: int
    frame_end: int
    frame_step: int = 1
    frame_current: int | None = None
    fps: float = 24.0
    resolution_x: int
    resolution_y: int
    resolution_percentage: int = 100
    samples: int | None = None
    output_format: str = "PNG"
    camera: str | None = None
    uses_compositor: bool = False


class Inspection(BaseModel):
    """What inspect_scene.py reports about the main .blend (extra keys are kept)."""

    model_config = {"extra": "allow"}

    blender_version: str
    scene: str
    scenes: list[str] = Field(default_factory=list)
    engine: str
    frame_start: int
    frame_end: int
    frame_step: int = 1
    fps: float
    resolution_x: int
    resolution_y: int
    resolution_percentage: int
    samples: int | None = None
    output_format: str
    camera: str | None = None
    view_layers: list[str] = Field(default_factory=list)
    missing_files: list[str] = Field(default_factory=list)
    absolute_paths: list[str] = Field(default_factory=list)
    frame_current: int | None = None
    uses_compositor: bool = False
    # Every scene (files inspected before this was added have none: only ``scene`` can render).
    scene_details: list[SceneDetails] = Field(default_factory=list)

    def details(self, name: str) -> SceneDetails | None:
        return next((s for s in self.scene_details if s.name == name), None)


class ProjectInfo(BaseModel):
    id: str
    sha256: str
    filename: str
    kind: Literal["blend", "zip"]
    main_blend: str
    size: int
    blender_series: str  # from the file header, e.g. "4.5"
    blender_version: str | None  # exact build used to inspect, e.g. "4.5.9"
    status: ProjectStatus
    error: str | None = None
    inspection: Inspection | None = None
    created_at: datetime


# --------------------------------------------------------------------------- jobs and tasks

Engine = Literal["CYCLES", "EEVEE", "WORKBENCH"]
OutputFormat = Literal["PNG", "JPEG", "TIFF", "WEBP", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "SCENE"]
# Formats an MP4 can be made from (display-ready, not linear light).
VIDEO_SOURCE_FORMATS = ("PNG", "JPEG", "TIFF", "WEBP")
EXR_CODECS = ("ZIP", "PIZ", "DWAA", "DWAB", "ZIPS", "RLE", "PXR24", "B44", "B44A", "NONE")


class ImageOptions(BaseModel):
    """Details of the chosen file format; anything left out keeps Blender's default."""

    color_depth: Literal["8", "16", "32"] | None = None  # PNG/TIFF: 8 or 16; EXR: 16 (half) or 32 (float)
    color_mode: Literal["BW", "RGB", "RGBA"] | None = None
    quality: int | None = Field(default=None, ge=0, le=100)  # JPEG and WebP
    compression: int | None = Field(default=None, ge=0, le=100)  # PNG
    exr_codec: Literal["ZIP", "PIZ", "DWAA", "DWAB", "ZIPS", "RLE", "PXR24", "B44", "B44A", "NONE"] | None = None

    def problems(self, fmt: str) -> list[str]:
        out = []
        depths = {"PNG": ("8", "16"), "TIFF": ("8", "16"), "OPEN_EXR": ("16", "32"),
                  "OPEN_EXR_MULTILAYER": ("16", "32"), "JPEG": ("8",), "WEBP": ("8",)}
        if self.color_depth and fmt in depths and self.color_depth not in depths[fmt]:
            out.append(f"{fmt} takes colour depth {' or '.join(depths[fmt])}, not {self.color_depth}")
        if self.quality is not None and fmt not in ("JPEG", "WEBP", "SCENE"):
            out.append("quality applies to JPEG and WebP only")
        if self.compression is not None and fmt not in ("PNG", "SCENE"):
            out.append("compression applies to PNG only")
        if self.exr_codec and not fmt.startswith("OPEN_EXR") and fmt != "SCENE":
            out.append("an EXR codec applies to OpenEXR only")
        if self.color_mode == "RGBA" and fmt == "JPEG":
            out.append("JPEG has no alpha channel")
        return out


def scene_folder(name: str) -> str:
    """A safe folder name for a scene's frames."""
    import re

    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" ._") or "scene"
    return cleaned[:80]


# Named priorities; the API takes any whole number, higher first.
PRIORITY_PRESETS = {"Low": -50, "Normal": 0, "High": 50, "Urgent": 100}


class JobCreate(BaseModel):
    project_id: str
    name: str | None = Field(default=None, max_length=200)
    frame_start: int | None = None  # default: the scene's range
    frame_end: int | None = None
    frame_step: int = Field(default=1, ge=1)
    # Frames per task. Leave out to let the farm size chunks from measured render time.
    chunk_size: int | None = Field(default=None, ge=1, le=10_000)
    # Split one still frame into tiles, e.g. "4x4" (rows x columns). Cycles only.
    tiles: str | None = Field(default=None, pattern=TILES_PATTERN)
    frame: int | None = None  # the still frame to tile; default: the scene's current frame
    tile_margin_px: int = Field(default=32, ge=0, le=512)
    # Also make an MP4 from the frames once they are all rendered (PNG/JPEG/TIFF frames).
    make_video: bool = False
    output_format: OutputFormat = "PNG"  # SCENE: as set in each scene's Output Properties
    image: ImageOptions | None = None
    # Scenes to render, each with its own frame range (unless frame_start/frame_end are
    # given). Leave out for the scene that was active when the file was saved.
    scenes: list[str] | None = Field(default=None, min_length=1, max_length=64)
    all_scenes: bool = False
    # Also copy finished frames (and the video) to the farm's copy folder, e.g. a NAS.
    # None: the farm's default. copy_subfolder: folder inside it (default: the job name).
    copy_frames: bool | None = None
    copy_subfolder: str | None = Field(default=None, max_length=200)
    cycles_device: CyclesDevice = "AUTO"
    worker_os: JobOS = "any"
    engine: Engine | None = None  # default: the scene's engine
    samples: int | None = Field(default=None, ge=1)
    resolution_pct: int | None = Field(default=None, ge=1, le=1000)
    blender_version: str | None = Field(default=None, pattern=VERSION_PATTERN)
    priority: int = 0
    allow_scripts: bool = False  # run Python embedded in the .blend (drivers, rigs)
    max_attempts: int = Field(default=3, ge=1, le=10)


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobUpdate(BaseModel):
    """Change where an unfinished job stands in the queue; give exactly one field."""

    priority: int | None = Field(default=None, ge=-100, le=100)
    # Move next to this job. The moved job takes on that job's priority.
    before: str | None = None
    after: str | None = None

    @model_validator(mode="after")
    def _one_change(self) -> JobUpdate:
        if sum(v is not None for v in (self.priority, self.before, self.after)) != 1:
            raise ValueError("give exactly one of priority, before or after")
        return self


class JobAction(StrEnum):
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"
    RETRY_FAILED = "retry-failed"
    KEEP = "keep"  # never removed by automatic cleanup
    UNKEEP = "unkeep"
    COPY_AGAIN = "copy-again"  # copy every finished file to the copy folder again


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskKind(StrEnum):
    INSPECT = "inspect"
    RENDER = "render"
    MERGE = "merge"  # stitch tiles into the final frame
    ENCODE = "encode"  # turn the finished frames into a video


class RenderSettings(BaseModel):
    def resolve_cycles_device(self, backends: list[str]) -> str | None:
        """Return a probed backend, CPU, or None if this worker cannot run the job."""
        policy = self.cycles_device
        if policy == "CPU":
            return "CPU"
        if policy in ("AUTO", "GPU"):
            return backends[0] if backends else ("CPU" if policy == "AUTO" else None)
        return next((b for b in policy.split(",") if b in backends), None)

    cycles_device: CyclesDevice = "AUTO"
    worker_os: JobOS = "any"
    engine: Engine | None = None
    output_format: OutputFormat = "PNG"
    image: ImageOptions | None = None
    scene: str | None = None  # render this scene instead of the file's active one
    samples: int | None = None
    resolution_pct: int | None = None
    allow_scripts: bool = False


class JobInfo(BaseModel):
    id: str
    project_id: str
    project_filename: str
    name: str
    status: JobStatus
    priority: int
    blender_version: str
    engine: Engine | None  # the engine that will render: job override or the scene's
    mode: Literal["animation", "tiled"] = "animation"
    adaptive_chunks: bool = False
    make_video: bool = False
    video_output_id: str | None = None
    tile_rows: int = 0
    tile_cols: int = 0
    tiles_done: int = 0
    frame_start: int
    frame_end: int
    frame_step: int
    chunk_size: int
    settings: RenderSettings
    tasks: dict[str, int]  # count per TaskStatus
    frames_total: int
    frames_done: int
    progress: float
    error: str | None = None
    keep: bool = False  # exempt from automatic cleanup
    scenes: list[JobScene] = Field(default_factory=list)  # empty: the file's active scene
    copy_dir: str | None = None  # where finished files are copied
    files_copied: int = 0
    copy_error: str | None = None
    video_output_ids: list[str] = Field(default_factory=list)  # one per scene
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class JobScene(BaseModel):
    name: str
    folder: str | None = None  # sub-folder of the results when the job has several scenes
    frame_start: int
    frame_end: int
    frame_step: int = 1
    engine: Engine | None = None
    fps: float = 24.0
    frames_total: int = 0
    frames_done: int = 0


class TaskInfo(BaseModel):
    id: str
    kind: TaskKind
    job_id: str | None
    scene: str | None = None
    project_id: str
    index: int
    frames: list[int]
    blender_version: str
    engine: Engine | None = None
    status: TaskStatus
    worker_id: str | None
    attempts: int
    max_attempts: int
    progress: float | None
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class AssignedProject(BaseModel):
    id: str
    sha256: str
    filename: str
    kind: Literal["blend", "zip"]
    main_blend: str
    size: int


class TileSpec(BaseModel):
    """Pixel rectangles in Blender's convention: origin bottom-left, end exclusive."""

    row: int  # 0 = bottom
    col: int
    rect: tuple[int, int, int, int]  # x0, y0, x1, y1 kept in the final image
    render_rect: tuple[int, int, int, int]  # rect plus margin, what the tile task renders
    width: int  # full image size in pixels
    height: int
    output_id: str | None = None  # set for the merge task once the tile is uploaded
    filename: str | None = None


class OutputRef(BaseModel):
    output_id: str
    filename: str
    frame: int | None = None


class TaskPayload(BaseModel):
    tile: TileSpec | None = None  # render task of a tiled job
    tiles: list[TileSpec] = Field(default_factory=list)  # merge task
    frame: int | None = None
    frames: list[OutputRef] = Field(default_factory=list)  # encode task: frames in order
    fps: float | None = None  # encode task
    folder: str | None = None  # scene folder of this task's outputs, for several scenes


class TaskAssignment(BaseModel):
    task: TaskInfo
    project: AssignedProject
    settings: RenderSettings
    skip_frames: list[int] = Field(default_factory=list)  # already on the coordinator
    lease_s: int
    payload: TaskPayload | None = None


class ClaimResponse(BaseModel):
    assignment: TaskAssignment | None = None


class TaskComplete(BaseModel):
    worker_id: str
    log_tail: str | None = None
    inspection: dict[str, Any] | None = None


class TaskFail(BaseModel):
    worker_id: str
    error: str = Field(max_length=4000)
    log_tail: str | None = None


class OutputInfo(BaseModel):
    id: str
    task_id: str
    frame: int | None
    filename: str
    size: int
    kind: Literal["frame", "tile", "video"] = "frame"
    scene: str | None = None
    path: str = ""  # where it goes in a download: "<scene folder>/<filename>" for several scenes
    has_thumb: bool = False
    created_at: datetime


# --------------------------------------------------------------------------- Blender builds


class BlenderBuild(BaseModel):
    version: str
    os: OSName
    arch: ArchName
    filename: str
    sha256: str
    size: int | None = None
    urls: list[str]  # same file on several sources; try in order


def engine_family(blender_engine: str | None) -> str | None:
    """Map Blender's engine id (BLENDER_EEVEE_NEXT, CYCLES, ...) to CYCLES/EEVEE/WORKBENCH."""
    if not blender_engine:
        return None
    if blender_engine == "CYCLES":
        return "CYCLES"
    if blender_engine.startswith("BLENDER_EEVEE"):
        return "EEVEE"
    if blender_engine == "BLENDER_WORKBENCH":
        return "WORKBENCH"
    return None  # third-party engine


class FarmEvent(BaseModel):
    """Pushed over /api/events when something changes; clients re-read what they show."""

    type: str  # job, task, worker, project, notice
    id: str
    job_id: str | None = None
    # Only for type "notice": something a person would want to hear about.
    event: str | None = None  # job.done, job.failed, worker.offline, ...
    title: str | None = None
    message: str | None = None


NOTICE_EVENTS = (
    "job.started", "job.done", "job.failed", "job.cancelled",
    "task.failed", "worker.online", "worker.offline",
)
WebhookKind = Literal["json", "ntfy", "discord", "slack"]


class WebhookCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(pattern=r"^https?://")
    kind: WebhookKind = "json"
    events: list[str] = Field(default_factory=list)  # empty: every event
    secret: str | None = Field(default=None, max_length=200)  # json kind: HMAC-SHA256 signature
    enabled: bool = True


class WebhookUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, pattern=r"^https?://")
    events: list[str] | None = None
    secret: str | None = None
    enabled: bool | None = None


class WebhookInfo(BaseModel):
    id: str
    name: str
    url: str
    kind: WebhookKind
    events: list[str]
    has_secret: bool
    enabled: bool
    last_status: str | None = None  # "200", "error: ...", or None if never sent
    last_sent_at: datetime | None = None

HeartbeatRequest.model_rebuild()


# --------------------------------------------------------------------------- storage


class StoragePolicy(BaseModel):
    """What automatic cleanup removes. ``None`` turns a limit off."""

    # Finished jobs (done, failed, cancelled) and unused projects older than this are removed.
    retention_days: float | None = Field(default=None, gt=0)
    # Results + projects + uploads above this: remove the oldest finished jobs first.
    max_storage_gb: float | None = Field(default=None, gt=0)
    # The coordinator's LAN copies of Blender builds; least recently used go first.
    blender_cache_gb: float | None = Field(default=None, gt=0)


class StorageUsage(BaseModel):
    results_bytes: int
    projects_bytes: int
    uploads_bytes: int
    blender_cache_bytes: int
    disk_free_bytes: int

    @property
    def farm_bytes(self) -> int:  # what max_storage_gb limits
        return self.results_bytes + self.projects_bytes + self.uploads_bytes


class CleanupReport(BaseModel):
    dry_run: bool
    jobs: list[str] = Field(default_factory=list)  # "name (id)"
    projects: list[str] = Field(default_factory=list)
    uploads: int = 0
    blender_builds: list[str] = Field(default_factory=list)
    freed_bytes: int = 0
    # Still above max_storage_gb after removing everything allowed (running or kept jobs).
    over_limit: bool = False
    finished_at: datetime


class StorageInfo(BaseModel):
    policy: StoragePolicy
    usage: StorageUsage
    farm_bytes: int
    last_cleanup: CleanupReport | None = None


# --------------------------------------------------------------------------- copying finished frames


class CopySettings(BaseModel):
    """Copy finished frames to a folder the coordinator can write, such as a NAS share."""

    folder: str | None = Field(default=None, max_length=1000)  # a NAS share or mounted folder
    by_default: bool = False  # copy every job unless it says otherwise
