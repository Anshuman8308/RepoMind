"""Bug hunt endpoints: find bugs without an issue, then prove each one.

A hunt is a queued job. Discovery reviews the highest-ranked files and queues
one ordinary repair run per suspected bug; each run requires a regression test
that fails on the original code and passes with the fix, so the hunt's
``verified`` count only includes bugs that were demonstrated, not just claimed.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from patchpilot_core.config import get_settings
from patchpilot_core.enums import JobType
from patchpilot_core.errors import NotFoundError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import store
from ..db import get_db
from ..orm import Job, Run
from ..policy import build_run_config, check_repository_source
from ..schemas import HuntCreate, HuntResponse, HuntRunResponse
from ..services import create_hunt

router = APIRouter(prefix="/hunts", tags=["hunts"])


def _to_response(session: Session, job: Job) -> HuntResponse:
    payload: dict[str, Any] = dict(job.payload or {})
    result: dict[str, Any] = dict(job.result or {})
    repository = result.get("repository") or payload.get("repository") or {}
    config = payload.get("config") or {}
    report = result.get("report") or {}

    entries = result.get("runs") or []
    statuses = {
        row.id: row
        for row in session.scalars(
            select(Run).where(Run.id.in_([entry["run_id"] for entry in entries]))
        )
    }
    runs = []
    for entry in entries:
        row = statuses.get(entry["run_id"])
        runs.append(
            HuntRunResponse(
                run_id=entry["run_id"],
                status=row.status if row is not None else "missing",
                stop_reason=row.stop_reason if row is not None else None,
                finding=entry.get("finding") or {},
            )
        )
    return HuntResponse(
        id=job.id,
        status=job.status,
        error=job.error,
        repository_url=str(repository.get("url", "")),
        branch=repository.get("branch"),
        model=str(config.get("model", "")),
        focus=payload.get("focus"),
        created_at=job.created_at,
        finished_at=job.finished_at,
        files_scanned=list(report.get("files_scanned") or []),
        rejected=list(report.get("rejected") or []),
        runs=runs,
        verified=sum(1 for run in runs if run.status == "fixed"),
        discovery_input_tokens=int(report.get("input_tokens") or 0),
        discovery_output_tokens=int(report.get("output_tokens") or 0),
        reviewed_by=list(report.get("answered_by") or []),
    )


@router.post(
    "",
    response_model=HuntResponse,
    status_code=202,
    summary="Hunt for bugs in a repository, without an issue",
)
def create(payload: HuntCreate, session: Session = Depends(get_db)) -> HuntResponse:
    settings = get_settings()
    check_repository_source(payload.repository_url, settings)
    config = build_run_config(payload, settings)
    hunt_id = create_hunt(
        repository=payload.to_repository_spec(),
        config=config,
        focus=payload.focus,
        max_findings=payload.max_findings,
        settings=settings,
    )
    session.expire_all()
    return _to_response(session, store.get_job(session, hunt_id))


@router.get("", response_model=list[HuntResponse], summary="Recent bug hunts")
def index(
    limit: int = Query(20, ge=1, le=100), session: Session = Depends(get_db)
) -> list[HuntResponse]:
    jobs = session.scalars(
        select(Job)
        .where(Job.type == str(JobType.BUG_HUNT))
        .order_by(Job.created_at.desc())
        .limit(limit)
    )
    return [_to_response(session, job) for job in jobs]


@router.get("/{hunt_id}", response_model=HuntResponse, summary="A bug hunt and its runs")
def detail(hunt_id: str, session: Session = Depends(get_db)) -> HuntResponse:
    job = store.get_job(session, hunt_id)
    if job.type != str(JobType.BUG_HUNT):
        raise NotFoundError(f"hunt {hunt_id} was not found")
    return _to_response(session, job)
