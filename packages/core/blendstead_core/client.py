"""REST client for the coordinator, shared by the worker, CLI and MCP server."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .download import ProgressFn, download, sha256_file
from .schemas import (
    BlenderBuild,
    ClaimResponse,
    HeartbeatRequest,
    HeartbeatResponse,
    JobCreate,
    JobInfo,
    JobStatus,
    JobUpdate,
    OutputInfo,
    ProjectInfo,
    ProjectStatus,
    RegisterRequest,
    RegisterResponse,
    TaskAssignment,
    TaskComplete,
    TaskFail,
    TaskInfo,
    UploadComplete,
    UploadCreate,
    UploadInfo,
    WorkerCommand,
    WorkerCommandRequest,
    WorkerInfo,
    WorkerUpdate,
)


class FarmAPIError(Exception):
    def __init__(self, status_code: int, detail: Any):
        super().__init__(f"HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class FarmClient:
    """Synchronous client. Pass ``http`` to reuse an existing httpx.Client (e.g. in tests)."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        http: httpx.Client | None = None,
        timeout: float = 30.0,
    ):
        self._auth = {"Authorization": f"Bearer {token}"}
        self._owns_http = http is None
        if http is None:
            from .net import coordinator_verify

            http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout,
                                verify=coordinator_verify(base_url))
        self._http = http

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> FarmClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _request(self, method: str, path: str, *, auth: bool = True, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}) or {})
        if auth:
            headers.update(self._auth)
        resp = self._http.request(method, path, headers=headers, **kwargs)
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except ValueError:
                detail = resp.text
            raise FarmAPIError(resp.status_code, detail)
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    # --- general ---
    def health(self) -> dict[str, Any]:
        return self._request("GET", "/api/health", auth=False)

    # --- workers ---
    def register(self, req: RegisterRequest) -> RegisterResponse:
        data = self._request("POST", "/api/workers/register", json=req.model_dump(mode="json"))
        return RegisterResponse.model_validate(data)

    def heartbeat(self, worker_id: str, req: HeartbeatRequest) -> HeartbeatResponse:
        data = self._request(
            "POST", f"/api/workers/{worker_id}/heartbeat", json=req.model_dump(mode="json")
        )
        return HeartbeatResponse.model_validate(data)

    def list_workers(self) -> list[WorkerInfo]:
        return [WorkerInfo.model_validate(w) for w in self._request("GET", "/api/workers")]

    def get_worker(self, worker_id: str) -> WorkerInfo:
        return WorkerInfo.model_validate(self._request("GET", f"/api/workers/{worker_id}"))

    def update_worker(self, worker_id: str, update: WorkerUpdate) -> WorkerInfo:
        data = self._request(
            "PATCH", f"/api/workers/{worker_id}", json=update.model_dump(exclude_none=True)
        )
        return WorkerInfo.model_validate(data)

    def send_command(self, worker_id: str, command: WorkerCommand) -> None:
        self._request(
            "POST",
            f"/api/workers/{worker_id}/commands",
            json=WorkerCommandRequest(command=command).model_dump(mode="json"),
        )

    # --- uploads and projects ---
    def upload_file(
        self,
        path: str | Path,
        *,
        main_blend: str | None = None,
        on_progress: ProgressFn | None = None,
    ) -> ProjectInfo:
        """Upload a .blend or .zip in chunks and return the new (or existing) project."""
        path = Path(path)
        size = path.stat().st_size
        info = UploadInfo.model_validate(
            self._request(
                "POST",
                "/api/uploads",
                json=UploadCreate(
                    filename=path.name, size=size, sha256=sha256_file(path)
                ).model_dump(),
            )
        )
        received = set(info.received)
        with open(path, "rb") as f:
            for n in range(info.chunk_count):
                if n in received:
                    continue
                f.seek(n * info.chunk_size)
                self._request(
                    "PUT",
                    f"/api/uploads/{info.id}/chunks/{n}",
                    content=f.read(info.chunk_size),
                    headers={"Content-Type": "application/octet-stream"},
                )
                if on_progress:
                    on_progress(min((n + 1) * info.chunk_size, size), size)
        data = self._request(
            "POST",
            f"/api/uploads/{info.id}/complete",
            json=UploadComplete(main_blend=main_blend).model_dump(),
        )
        return ProjectInfo.model_validate(data)

    def get_project(self, project_id: str) -> ProjectInfo:
        return ProjectInfo.model_validate(self._request("GET", f"/api/projects/{project_id}"))

    def reinspect_project(self, project_id: str) -> ProjectInfo:
        return ProjectInfo.model_validate(
            self._request("POST", f"/api/projects/{project_id}/inspect")
        )

    def wait_for_project(self, project_id: str, timeout: float = 600, poll: float = 1) -> ProjectInfo:
        deadline = time.monotonic() + timeout
        while True:
            project = self.get_project(project_id)
            if project.status is not ProjectStatus.INSPECTING or time.monotonic() > deadline:
                return project
            time.sleep(poll)

    def download(self, path: str, dest: Path, sha256: str | None = None,
                 on_progress: ProgressFn | None = None) -> Path:
        """Download a coordinator path (e.g. /api/blender/cache/...) with resume and checksum."""
        return download(self._http, path, dest, sha256=sha256, headers=self._auth, on_progress=on_progress)

    def download_output(self, job_id: str, output_id: str, dest: Path) -> Path:
        return download(self._http, f"/api/jobs/{job_id}/outputs/{output_id}", dest, headers=self._auth)

    def prefetch_blender(self, version: str) -> str:
        return self._request("POST", "/api/blender/prefetch", json={"version": version})["version"]

    def download_project(self, project_id: str, dest: Path, sha256: str | None = None) -> Path:
        return download(
            self._http, f"/api/projects/{project_id}/archive", dest, sha256=sha256,
            headers=self._auth,
        )

    # --- jobs ---
    def submit_job(self, job: JobCreate) -> JobInfo:
        if job.worker_os != "any":
            # Older coordinators ignore unknown submission fields. Require an explicit
            # capability before sending a restriction, not just a version guess.
            try:
                health = self.health()
            except (httpx.HTTPError, FarmAPIError, ValueError, AttributeError) as exc:
                raise FarmAPIError(503, "Cannot verify coordinator OS restriction support; "
                                   "no render job was submitted.") from exc
            caps = health.get("capabilities") if isinstance(health, dict) else None
            if not isinstance(caps, dict) or caps.get("worker_os") is not True:
                raise FarmAPIError(409, "Coordinator does not advertise worker_os support. "
                                   "Upgrade the coordinator or choose Any OS.")
        response = self._request("POST", "/api/jobs", json=job.model_dump(exclude_none=True))
        if job.worker_os != "any":
            settings = response.get("settings") if isinstance(response, dict) else None
            if not isinstance(settings, dict) or settings.get("worker_os") != job.worker_os:
                job_id = response.get("id", "unknown") if isinstance(response, dict) else "unknown"
                raise FarmAPIError(502, f"Coordinator did not confirm the requested worker OS "
                                   f"(job ID: {job_id}). A job may already exist; inspect the farm "
                                   "before retrying.")
        return JobInfo.model_validate(response)

    def get_job(self, job_id: str) -> JobInfo:
        return JobInfo.model_validate(self._request("GET", f"/api/jobs/{job_id}"))

    def list_jobs(self, status: JobStatus | None = None, limit: int = 50) -> list[JobInfo]:
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status.value
        return [JobInfo.model_validate(j) for j in self._request("GET", "/api/jobs", params=params)]

    def update_job(self, job_id: str, update: JobUpdate) -> JobInfo:
        """Change an unfinished job's priority or place in the queue."""
        return JobInfo.model_validate(
            self._request("PATCH", f"/api/jobs/{job_id}", json=update.model_dump(exclude_none=True))
        )

    def list_tasks(self, job_id: str) -> list[TaskInfo]:
        return [TaskInfo.model_validate(t) for t in self._request("GET", f"/api/jobs/{job_id}/tasks")]

    def wait_for_job(
        self,
        job_id: str,
        timeout: float = 3600,
        poll: float = 2,
        on_update: Callable[[JobInfo], None] | None = None,
    ) -> JobInfo:
        deadline = time.monotonic() + timeout
        while True:
            job = self.get_job(job_id)
            if on_update:
                on_update(job)
            if job.status in (JobStatus.DONE, JobStatus.FAILED) or time.monotonic() > deadline:
                return job
            time.sleep(poll)

    def list_outputs(self, job_id: str) -> list[OutputInfo]:
        return [
            OutputInfo.model_validate(o) for o in self._request("GET", f"/api/jobs/{job_id}/outputs")
        ]

    def download_job_zip(self, job_id: str, dest: Path) -> Path:
        return download(self._http, f"/api/jobs/{job_id}/download.zip", dest, headers=self._auth)

    def get_task_log(self, task_id: str) -> str:
        resp = self._http.get(f"/api/tasks/{task_id}/log", headers=self._auth)
        if resp.status_code >= 400:
            raise FarmAPIError(resp.status_code, resp.text)
        return resp.text

    # --- worker side ---
    def claim(self, worker_id: str, wait_s: float = 25) -> TaskAssignment | None:
        data = self._request(
            "POST",
            f"/api/workers/{worker_id}/claim",
            params={"wait_s": wait_s},
            timeout=httpx.Timeout(30.0, read=max(30.0, math.ceil(wait_s) + 15)),
        )
        return ClaimResponse.model_validate(data).assignment

    def resolve_blender(self, version: str, os: str, arch: str) -> BlenderBuild:
        data = self._request(
            "GET", "/api/blender/resolve", params={"version": version, "os": os, "arch": arch},
            timeout=httpx.Timeout(120.0),
        )
        return BlenderBuild.model_validate(data)

    def upload_output(self, task_id: str, worker_id: str, path: Path) -> OutputInfo:
        def chunks():
            with open(path, "rb") as f:
                while block := f.read(1024 * 1024):
                    yield block

        data = self._request(
            "PUT",
            f"/api/tasks/{task_id}/outputs/{path.name}",
            params={"worker_id": worker_id},
            content=chunks(),
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(path.stat().st_size),
            },
            timeout=httpx.Timeout(300.0),
        )
        return OutputInfo.model_validate(data)

    def complete_task(self, task_id: str, body: TaskComplete) -> TaskInfo:
        return TaskInfo.model_validate(
            self._request("POST", f"/api/tasks/{task_id}/complete", json=body.model_dump())
        )

    def fail_task(self, task_id: str, body: TaskFail) -> TaskInfo:
        return TaskInfo.model_validate(
            self._request("POST", f"/api/tasks/{task_id}/fail", json=body.model_dump())
        )
