"""Pydantic models shared by the coordinator API and its clients."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

WORKER_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

OSName = Literal["windows", "linux", "macos"]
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


class HeartbeatResponse(BaseModel):
    commands: list[WorkerCommand] = Field(default_factory=list)
    heartbeat_interval_s: int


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
    last_seen: datetime
    registered_at: datetime


class WorkerUpdate(BaseModel):
    enabled: bool | None = None
    draining: bool | None = None


class WorkerCommandRequest(BaseModel):
    command: WorkerCommand
