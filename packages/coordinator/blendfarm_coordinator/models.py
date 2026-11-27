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
