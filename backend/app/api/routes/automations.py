"""Automation endpoints: status, action catalogue, policies, runs.

All mutating endpoints are guarded by the engine switch: while
`AUTOMATION_ENGINE_ENABLED` is false they answer 409 with the verbatim blocker
reason, so the UI can show *why* instead of a generic failure.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi import status as http_status
from sqlalchemy.orm import Session

from app.api.actor import guard_automation, request_id, resolve_actor
from app.automations.actions import action_catalog
from app.automations.engine import (
    automation_status,
    create_policy,
    get_policy_or_none,
    list_policies,
    list_runs,
    set_policy_enabled,
    trigger_manual,
    update_policy,
)
from app.core.config import get_settings
from app.database.session import get_db
from app.models import AutomationRun, RunStatus
from app.schemas.automation import (
    ActionCatalogResponse,
    AutomationStatusResponse,
    ManualTriggerRequest,
    PolicyCreate,
    PolicyEnabledUpdate,
    PolicyListResponse,
    PolicyRead,
    PolicyUpdate,
    RunListResponse,
    RunRead,
)

router = APIRouter(prefix="/automations", tags=["automations"])

Pagination = Annotated[int, Query(ge=1, le=500)]


@router.get("/status", response_model=AutomationStatusResponse)
def get_automation_status(session: Session = Depends(get_db)) -> AutomationStatusResponse:
    body = automation_status(session, get_settings())
    if body["recently_expired"]:
        # The read-time sweep wrote EXPIRED transitions; make them durable.
        session.commit()
    return AutomationStatusResponse(**body)


@router.get("/actions", response_model=ActionCatalogResponse)
def get_action_catalog() -> ActionCatalogResponse:
    return ActionCatalogResponse(actions=action_catalog())


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


@router.get("/policies", response_model=PolicyListResponse)
def policies(
    enabled: bool | None = Query(default=None),
    limit: Pagination = 100,
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> PolicyListResponse:
    rows, total = list_policies(session, enabled=enabled, limit=limit, offset=offset)
    return PolicyListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[PolicyRead.model_validate(row) for row in rows],
    )


@router.post(
    "/policies",
    response_model=PolicyRead,
    status_code=http_status.HTTP_201_CREATED,
    responses={
        409: {"description": "Automation engine disabled"},
        422: {"description": "Invalid name, trigger, action or risk level"},
    },
)
def create(
    policy: PolicyCreate, request: Request, session: Session = Depends(get_db)
) -> PolicyRead:
    settings = get_settings()

    @guard_automation
    def _create() -> PolicyRead:
        row = create_policy(
            session,
            settings,
            name=policy.name,
            description=policy.description,
            trigger_kind=policy.trigger_kind,
            trigger_config=policy.trigger_config,
            action_type=policy.action_type,
            action_config=policy.action_config,
            risk_level=policy.risk_level,
            # Phase 6: a new policy never starts enabled.
            enabled=False,
            actor=resolve_actor(request),
            correlation_id=request_id(request),
        )
        return PolicyRead.model_validate(row)

    created = _create()
    session.commit()
    return created


@router.get("/policies/{policy_id}", response_model=PolicyRead)
def policy_detail(
    policy_id: uuid.UUID, session: Session = Depends(get_db)
) -> PolicyRead:
    row = get_policy_or_none(session, policy_id)
    if row is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"automation policy {policy_id} not found",
        )
    return PolicyRead.model_validate(row)


@router.patch("/policies/{policy_id}", response_model=PolicyRead)
def update(
    policy_id: uuid.UUID,
    payload: PolicyUpdate,
    request: Request,
    session: Session = Depends(get_db),
) -> PolicyRead:
    settings = get_settings()
    row = get_policy_or_none(session, policy_id)
    if row is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"automation policy {policy_id} not found",
        )

    @guard_automation
    def _update() -> PolicyRead:
        updated = update_policy(
            session,
            settings,
            row,
            name=payload.name,
            description=payload.description,
            trigger_kind=payload.trigger_kind,
            trigger_config=payload.trigger_config,
            action_type=payload.action_type,
            action_config=payload.action_config,
            risk_level=payload.risk_level,
            actor=resolve_actor(request),
            correlation_id=request_id(request),
        )
        return PolicyRead.model_validate(updated)

    result = _update()
    session.commit()
    return result


@router.post("/policies/{policy_id}/enable", response_model=PolicyRead)
def enable(
    policy_id: uuid.UUID,
    payload: PolicyEnabledUpdate,
    request: Request,
    session: Session = Depends(get_db),
) -> PolicyRead:
    settings = get_settings()
    row = get_policy_or_none(session, policy_id)
    if row is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"automation policy {policy_id} not found",
        )

    @guard_automation
    def _enable() -> PolicyRead:
        updated = set_policy_enabled(
            session,
            settings,
            row,
            enabled=payload.enabled,
            actor=resolve_actor(request),
            correlation_id=request_id(request),
        )
        return PolicyRead.model_validate(updated)

    result = _enable()
    session.commit()
    return result


@router.post(
    "/policies/{policy_id}/trigger",
    response_model=RunRead,
    status_code=http_status.HTTP_201_CREATED,
    responses={
        409: {"description": "Automation engine disabled"},
        422: {"description": "Policy is disabled or unknown"},
    },
)
def trigger(
    policy_id: uuid.UUID,
    payload: ManualTriggerRequest,
    request: Request,
    session: Session = Depends(get_db),
) -> RunRead:
    """Explicitly propose this policy's action now (creates a pending approval)."""
    settings = get_settings()
    row = get_policy_or_none(session, policy_id)
    if row is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"automation policy {policy_id} not found",
        )

    @guard_automation
    def _trigger() -> RunRead:
        run = trigger_manual(
            session,
            settings,
            policy=row,
            actor=resolve_actor(request),
            reason=payload.reason,
            correlation_id=request_id(request),
        )
        return RunRead.model_validate(run)

    result = _trigger()
    session.commit()
    return result


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


@router.get("/runs", response_model=RunListResponse)
def runs(
    status_filter: RunStatus | None = Query(default=None, alias="status"),
    policy_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> RunListResponse:
    rows, total = list_runs(
        session,
        status_filter=status_filter,
        policy_id=policy_id,
        limit=limit,
        offset=offset,
    )
    return RunListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[RunRead.model_validate(row) for row in rows],
    )


@router.get("/runs/{run_id}", response_model=RunRead)
def run_detail(run_id: uuid.UUID, session: Session = Depends(get_db)) -> RunRead:
    row = session.get(AutomationRun, run_id)
    if row is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"automation run {run_id} not found",
        )
    return RunRead.model_validate(row)


@router.get("/policies/{policy_id}/runs", response_model=RunListResponse)
def policy_runs(
    policy_id: uuid.UUID,
    status_filter: RunStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> RunListResponse:
    if get_policy_or_none(session, policy_id) is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"automation policy {policy_id} not found",
        )
    rows, total = list_runs(
        session,
        status_filter=status_filter,
        policy_id=policy_id,
        limit=limit,
        offset=offset,
    )
    return RunListResponse(
        total=total,
        count=len(rows),
        limit=limit,
        offset=offset,
        items=[RunRead.model_validate(row) for row in rows],
    )


__all__ = ["router"]
