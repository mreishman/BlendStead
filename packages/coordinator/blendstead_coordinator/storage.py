"""Retention and storage limits: remove old results so the coordinator's disk does not fill.

What cleanup may remove, in this order:
1. Unfinished uploads older than ``upload_expiry_h``.
2. Finished jobs (done, failed, cancelled) older than ``retention_days``, with their results.
3. Projects that no job uses any more and that are older than ``retention_days``.
4. While results + projects + uploads exceed ``max_storage_gb``: the oldest finished jobs,
   then the oldest unused projects.
5. LAN copies of Blender builds above ``blender_cache_gb``, least recently used first.

Queued, running and paused jobs are never removed, nor jobs marked "keep" (or their projects).
"""

from __future__ import annotations

import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session, delete, select

from blendstead_core.schemas import CleanupReport, StorageInfo, StoragePolicy, StorageUsage

from .config import Settings
from .events import mark
from .models import FarmSetting, Job, Project, Task, Upload, UploadChunk
from .scheduler import delete_job

log = logging.getLogger("blendstead.storage")

FINISHED = ("done", "failed", "cancelled")
POLICY_KEY = "storage_policy"
GB = 1024**3
DAY = 86400.0


# --------------------------------------------------------------------------- policy


def load_policy(session: Session, settings: Settings) -> StoragePolicy:
    """The stored policy, or the coordinator's start-up defaults if none was saved."""
    row = session.get(FarmSetting, POLICY_KEY)
    if row is not None:
        return StoragePolicy.model_validate_json(row.value_json)
    return StoragePolicy(
        retention_days=settings.retention_days,
        max_storage_gb=settings.max_storage_gb,
        blender_cache_gb=settings.blender_cache_gb,
    )


def save_policy(session: Session, policy: StoragePolicy) -> None:
    row = session.get(FarmSetting, POLICY_KEY) or FarmSetting(key=POLICY_KEY, value_json="{}")
    row.value_json = policy.model_dump_json()
    session.add(row)


# --------------------------------------------------------------------------- measuring


def tree_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.stat(os.path.join(root, name)).st_size
            except OSError:  # removed while walking
                pass
    return total


def usage(settings: Settings, blender_cache_dir: Path | None = None) -> StorageUsage:
    cache_dir = blender_cache_dir or settings.blender_cache_dir
    return StorageUsage(
        results_bytes=tree_size(settings.results_dir),
        projects_bytes=tree_size(settings.projects_dir),
        uploads_bytes=tree_size(settings.uploads_dir),
        blender_cache_bytes=tree_size(cache_dir),
        disk_free_bytes=shutil.disk_usage(settings.data_dir).free,
    )


def storage_info(session: Session, settings: Settings, last: CleanupReport | None) -> StorageInfo:
    u = usage(settings)
    return StorageInfo(policy=load_policy(session, settings), usage=u, farm_bytes=u.farm_bytes, last_cleanup=last)


# --------------------------------------------------------------------------- removing


def delete_project(session: Session, project: Project, projects_dir: Path) -> None:
    """Remove an unused project: its inspection tasks, its row and its files."""
    session.exec(delete(Task).where(Task.project_id == project.id, Task.job_id.is_(None)))  # type: ignore[call-overload,union-attr]
    mark(session, "project", project.id)
    session.delete(project)
    shutil.rmtree(projects_dir / project.sha256, ignore_errors=True)


def _label(name: str, item_id: str) -> str:
    return f"{name} ({item_id[:8]})"


class Cleaner:
    """Runs cleanup passes; remembers the last report for the dashboard."""

    def __init__(self, engine, settings: Settings, blender_cache=None):
        self.engine = engine
        self.settings = settings
        self.blender_cache = blender_cache  # BlenderCache, to skip builds being downloaded
        self.last: CleanupReport | None = None

    def run(self, now: float, *, dry_run: bool = False) -> CleanupReport:
        with Session(self.engine) as session:
            report = self._run(session, load_policy(session, self.settings), now, dry_run)
            if dry_run:
                session.rollback()
            else:
                session.commit()
        if not dry_run:
            self.last = report
            if report.jobs or report.projects or report.uploads or report.blender_builds:
                log.info(
                    "cleanup removed %d jobs, %d projects, %d uploads, %d Blender builds (%.1f GB)",
                    len(report.jobs), len(report.projects), report.uploads,
                    len(report.blender_builds), report.freed_bytes / GB,
                )
        return report

    def _run(self, session: Session, policy: StoragePolicy, now: float, dry_run: bool) -> CleanupReport:
        s = self.settings
        report = CleanupReport(dry_run=dry_run, finished_at=datetime.fromtimestamp(now, UTC))

        def remove_job(job: Job) -> int:
            size = tree_size(s.results_dir / job.id)
            report.jobs.append(_label(job.name, job.id))
            if not dry_run:
                delete_job(session, job, s.results_dir)
                session.flush()  # before any project it used is deleted (foreign keys)
            return size

        def remove_project(project: Project) -> int:
            size = tree_size(s.projects_dir / project.sha256)
            report.projects.append(_label(project.filename, project.id))
            removed_projects.add(project.id)
            if not dry_run:
                delete_project(session, project, s.projects_dir)
            return size

        removed_jobs: set[str] = set()
        removed_projects: set[str] = set()

        def unused_projects() -> list[Project]:
            """Oldest first; not inspecting and not used by any remaining job."""
            used = {
                pid for pid, jid in session.exec(select(Job.project_id, Job.id))
                if jid not in removed_jobs
            }
            return [
                p for p in session.exec(select(Project).order_by(Project.created_at))
                if p.id not in used and p.id not in removed_projects and p.status != "inspecting"
            ]

        # 1. Abandoned uploads.
        expiry = now - s.upload_expiry_h * 3600
        for up in session.exec(select(Upload).where(Upload.created_at < expiry)).all():
            report.uploads += 1
            folder = s.uploads_dir / up.id
            report.freed_bytes += tree_size(folder)
            if not dry_run:
                shutil.rmtree(folder, ignore_errors=True)
                session.exec(delete(UploadChunk).where(UploadChunk.upload_id == up.id))  # type: ignore[call-overload]
                session.delete(up)

        finished = list(session.exec(
            select(Job).where(Job.status.in_(FINISHED), Job.keep == False)  # type: ignore[attr-defined]  # noqa: E712
            .order_by(Job.finished_at, Job.created_at)
        ))

        # 2-3. Age.
        if policy.retention_days:
            cutoff = now - policy.retention_days * DAY
            for job in finished:
                if (job.finished_at or job.created_at) < cutoff:
                    report.freed_bytes += remove_job(job)
                    removed_jobs.add(job.id)
            for project in unused_projects():
                if project.created_at < cutoff:
                    report.freed_bytes += remove_project(project)

        # 4. Size.
        if policy.max_storage_gb:
            limit = int(policy.max_storage_gb * GB)
            used = (tree_size(s.results_dir) + tree_size(s.projects_dir) + tree_size(s.uploads_dir)
                    - (report.freed_bytes if dry_run else 0))
            for job in finished:
                if used <= limit:
                    break
                if job.id not in removed_jobs:
                    freed = remove_job(job)
                    removed_jobs.add(job.id)
                    used -= freed
                    report.freed_bytes += freed
            for project in unused_projects():
                if used <= limit:
                    break
                freed = remove_project(project)
                used -= freed
                report.freed_bytes += freed
            report.over_limit = used > limit

        # 5. Blender builds kept for LAN workers.
        if policy.blender_cache_gb:
            report.freed_bytes += self._trim_blender_cache(int(policy.blender_cache_gb * GB), report, dry_run)
        return report

    def _trim_blender_cache(self, limit: int, report: CleanupReport, dry_run: bool) -> int:
        root = self.blender_cache.root if self.blender_cache else self.settings.blender_cache_dir
        if not root.is_dir():
            return 0
        busy = set(getattr(self.blender_cache, "_inflight", ()))
        builds = []
        for marker in root.glob("*.sha256"):
            archive = marker.with_suffix("")
            if archive.is_file() and archive.name not in busy:
                st = archive.stat()
                builds.append((max(st.st_atime, st.st_mtime), archive, st.st_size))
        total = tree_size(root)
        freed = 0
        for _used_at, archive, size in sorted(builds):  # least recently used first
            if total <= limit:
                break
            report.blender_builds.append(archive.name)
            if not dry_run:
                archive.with_name(archive.name + ".sha256").unlink(missing_ok=True)
                archive.unlink(missing_ok=True)
            total -= size
            freed += size
        return freed


def touch(path: Path) -> None:
    """Mark a cached build as just used (access times are often not updated by the OS)."""
    try:
        os.utime(path)
    except OSError:
        pass
