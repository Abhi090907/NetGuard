"""Approval and execution endpoints.

The two-step contract is enforced by the lifecycle map, not by the UI:

1. `POST /approvals/{run_id}/approve` (or reject) — a human decision.
2. `POST /automations/runs/{run_id}/execute` — an explicit, separate step.

There is no endpoint that does both, and the engine will not move an
`APPROVED` run forward on its own. Expired requests are swept on read, so the
queue only ever shows requests that a decision could still be made on.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.actor import guard_automation, request_id, resolve_actor
from app.automations.engine import (
    approve_run,
    cancel_run,
    execute_run,
    pending_approvals,
    reject_run,
)
from app.core.config import get_settings
from app.database.session import get_db
from app.schemas.automation import (
    ApprovalDecision,
    ApprovalDecisionRead,
    ApprovalQueueResponse,
    CancelRequest,
    RunRead,
)

router = APIRouter(prefix="/approvals", tags=["approvals"])
execution_router = APIRouter(prefix="/automations", tags=["approvals"])


@router.get("/pending", response_model=ApprovalQueueResponse)
def approvals_pending(session: Session = Depends(get_db)) -> ApprovalQueueResponse:
    rows = pending_approvals(session)
    # Always commit: the read-time sweep may have written EXPIRED transitions
    # even when the resulting queue is empty, and those must be durable.
    session.commit()
    return ApprovalQueueResponse(
        count=len(rows),
        items=[ApprovalDecisionRead.model_validate(row) for row in rows],
    )


@router.post("/{run_id}/approve", response_model=ApprovalDecisionRead)
def approvals_approve(
    run_id: uuid.UUID,
    payload: ApprovalDecision,
    request: Request,
    session: Session = Depends(get_db),
) -> ApprovalDecisionRead:
    @guard_automation
    def _approve() -> ApprovalDecisionRead:
        run = approve_run(
            session,
            run_id,
            actor=resolve_actor(request),
            comment=payload.comment,
            correlation_id=request_id(request),
        )
        return ApprovalDecisionRead.model_validate(run)

    result = _approve()
    session.commit()
    return result


@router.post("/{run_id}/reject", response_model=ApprovalDecisionRead)
def approvals_reject(
    run_id: uuid.UUID,
    payload: ApprovalDecision,
    request: Request,
    session: Session = Depends(get_db),
) -> ApprovalDecisionRead:
    @guard_automation
    def _reject() -> ApprovalDecisionRead:
        run = reject_run(
            session,
            run_id,
            actor=resolve_actor(request),
            comment=payload.comment,
            correlation_id=request_id(request),
        )
        return ApprovalDecisionRead.model_validate(run)

    result = _reject()
    session.commit()
    return result


# The explicit execution step. Deliberately a separate endpoint from approve:
# the operator decides, then decides again to run.


@execution_router.post(
    "/runs/{run_id}/execute",
    response_model=RunRead,
    responses={
        404: {"description": "No run with that id"},
        409: {"description": "Not approved, already executed, expired, or engine disabled"},
    },
)
def run_execute(
    run_id: uuid.UUID, request: Request, session: Session = Depends(get_db)
) -> RunRead:
    @guard_automation
    def _execute() -> RunRead:
        run = execute_run(
            session,
            get_settings(),
            run_id,
            actor=resolve_actor(request),
            correlation_id=request_id(request),
        )
        return RunRead.model_validate(run)

    result = _execute()
    session.commit()
    return result


@execution_router.post(
    "/runs/{run_id}/cancel",
    response_model=RunRead,
    responses={
        404: {"description": "No run with that id"},
        409: {"description": "Run is in a terminal status"},
    },
)
def run_cancel(
    run_id: uuid.UUID,
    payload: CancelRequest,
    request: Request,
    session: Session = Depends(get_db),
) -> RunRead:
    @guard_automation
    def _cancel() -> RunRead:
        run = cancel_run(
            session,
            run_id,
            actor=resolve_actor(request),
            reason=payload.reason,
            correlation_id=request_id(request),
        )
        return RunRead.model_validate(run)

    result = _cancel()
    session.commit()
    return result


__all__ = ["execution_router", "router"]
