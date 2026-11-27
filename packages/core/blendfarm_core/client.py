"""REST client for the coordinator, shared by the worker, CLI and MCP server."""

from __future__ import annotations

from typing import Any

import httpx

from .schemas import (
    HeartbeatRequest,
    HeartbeatResponse,
    RegisterRequest,
    RegisterResponse,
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
        self._http = http or httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)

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
