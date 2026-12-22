"""Database tables. Times are stored as Unix epoch seconds (UTC) to avoid
SQLite's lack of time zones."""

from __future__ import annotations

from sqlmodel import Field, SQLModel


class Worker(SQLModel, table=True):
    __tablename__ = "workers"

    id: str = Field(primary_key=True)
    name: str
    hostname: str
    agent_version: str
    capabilities_json: str  # WorkerCapabilities as JSON
    enabled: bool = True
    draining: bool = False
    reported_status: str = "idle"  # what the worker last said: idle | busy
    current_task_id: str | None = None
    progress: float | None = None
    pending_commands_json: str = "[]"  # delivered with the next heartbeat
    last_seen: float
    registered_at: float
    off_at: str | None = None  # daily turn-off time, "HH:MM" in the coordinator's time zone
    off_stop_now: bool = False  # at off_at, stop a running chunk instead of letting it finish
    off_next: float | None = None  # when off_at next comes around


class Upload(SQLModel, table=True):
    __tablename__ = "uploads"

    id: str = Field(primary_key=True)
    filename: str
    size: int
    chunk_size: int
    sha256: str | None = None
    created_at: float


class UploadChunk(SQLModel, table=True):
    __tablename__ = "upload_chunks"

    upload_id: str = Field(primary_key=True, foreign_key="uploads.id", ondelete="CASCADE")
    index: int = Field(primary_key=True)


class Project(SQLModel, table=True):
    __tablename__ = "projects"

    id: str = Field(primary_key=True)
    sha256: str = Field(index=True, unique=True)
    filename: str
    kind: str  # blend | zip
    main_blend: str  # file name (blend) or path inside the zip
    stored_name: str  # file under projects/{sha256}/
    size: int
    blender_series: str  # from the header, e.g. "4.5"
    blender_version: str | None = None  # exact build chosen for inspection
    status: str = "inspecting"  # inspecting | ready | invalid
    error: str | None = None
    inspection_json: str | None = None
    created_at: float


class Job(SQLModel, table=True):
    __tablename__ = "jobs"

    id: str = Field(primary_key=True)
    project_id: str = Field(foreign_key="projects.id", index=True)
    name: str
    status: str = "queued"
    priority: int = 0
    queue_rank: int = 0  # below 0: placed by hand, ahead of the rest of its priority
    blender_version: str
    frame_start: int
    frame_end: int
    frame_step: int = 1
    chunk_size: int
    settings_json: str  # RenderSettings
    engine: str | None = None  # CYCLES / EEVEE / WORKBENCH that will render
    mode: str = "animation"  # animation | tiled
    adaptive_chunks: bool = False
    make_video: bool = False
    tile_rows: int = 0
    tile_cols: int = 0
    max_attempts: int = 3
    keep: bool = False  # exempt from automatic cleanup
    error: str | None = None
    scenes_json: str = "[]"  # JobScene list; empty: the file's active scene
    copy_dir: str | None = None  # absolute folder finished files are copied to
    copy_error: str | None = None
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None


class Task(SQLModel, table=True):
    __tablename__ = "tasks"

    id: str = Field(primary_key=True)
    kind: str  # inspect | render
    job_id: str | None = Field(default=None, foreign_key="jobs.id", index=True)
    project_id: str = Field(foreign_key="projects.id")
    index: int = 0
    frames_json: str = "[]"
    blender_version: str
    settings_json: str  # RenderSettings
    engine: str | None = None  # CYCLES / EEVEE / WORKBENCH; None for inspect tasks
    payload_json: str | None = None  # TaskPayload: tile rectangle, or tiles to merge
    status: str = Field(default="queued", index=True)
    worker_id: str | None = None
    lease_expires_at: float | None = None
    attempts: int = 0
    max_attempts: int = 3
    progress: float | None = None
    error: str | None = None
    log_tail: str | None = None
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None


class Output(SQLModel, table=True):
    __tablename__ = "outputs"

    id: str = Field(primary_key=True)
    job_id: str = Field(foreign_key="jobs.id", index=True)
    task_id: str = Field(foreign_key="tasks.id")
    frame: int | None = None
    filename: str
    path: str  # relative to results_dir
    size: int
    kind: str = "frame"  # frame | tile | video
    scene: str | None = None  # the task's scene, when the job named scenes
    copied_at: float | None = None  # copied to the job's copy folder
    thumb_path: str | None = None  # small JPEG, relative to results_dir
    created_at: float


class BlenderRelease(SQLModel, table=True):
    """One downloadable build, from the release folder listing."""

    __tablename__ = "blender_releases"

    version: str = Field(primary_key=True)  # e.g. "4.5.9"
    os: str = Field(primary_key=True)
    arch: str = Field(primary_key=True)
    series: str = Field(index=True)  # "4.5"
    filename: str
    size: int | None = None
    sha256: str | None = None  # filled when first resolved
    fetched_at: float


class JobWorkerFailure(SQLModel, table=True):
    """How often a worker failed tasks of a job; after enough it gets no more of them."""

    __tablename__ = "job_worker_failures"

    job_id: str = Field(primary_key=True, foreign_key="jobs.id", ondelete="CASCADE")
    worker_id: str = Field(primary_key=True)
    failures: int = 0


class Webhook(SQLModel, table=True):
    __tablename__ = "webhooks"

    id: str = Field(primary_key=True)
    name: str
    url: str
    kind: str = "json"  # json | ntfy | discord | slack
    events_json: str = "[]"  # empty list: every event
    secret: str | None = None
    enabled: bool = True
    last_status: str | None = None
    last_sent_at: float | None = None
    created_at: float


class FarmSetting(SQLModel, table=True):
    """Settings changed at run time (dashboard, API); JSON values."""

    __tablename__ = "farm_settings"

    key: str = Field(primary_key=True)
    value_json: str
