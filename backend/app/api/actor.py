"""Shared helpers for the Phase 6 route modules.

`resolve_actor` is the single place that turns a request into an audit actor
identity. The system is deliberately single-user: there is no authentication
layer in Phase 6, so the caller identifies itself with an optional
`X-Actor` header (the dashboard sends a stable identity; the default is
`operator`). This is honest about what it is — a label, not a credential —
and the security documentation says so.

`guard_automation` wraps a route body with the domain-to-HTTP mapping for the
automation subsystem, so every endpoint refuses the same way.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from fastapi import HTTPException, Request, status

from app.automations.errors import (
    ApprovalExpiredError,
    AutomationEngineDisabledError,
    AutomationValidationError,
    RunNotFoundError,
    RunTransitionError,
    UnknownActionError,
)

DEFAULT_ACTOR = "operator"
_MAX_ACTOR_LENGTH = 128


def resolve_actor(request: Request) -> str:
    raw = (request.headers.get("X-Actor") or "").strip()
    if not raw:
        return DEFAULT_ACTOR
    return raw[:_MAX_ACTOR_LENGTH]


def request_id(request: Request) -> str | None:
    value = getattr(request.state, "request_id", None)
    return value if isinstance(value, str) else None


def guard_automation(handler: Callable[..., Any]) -> Callable[..., Any]:
    """Map the automation domain exceptions to stable HTTP statuses."""

    @wraps(handler)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return handler(*args, **kwargs)
        except RunNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc
        except (AutomationValidationError, UnknownActionError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        except (RunTransitionError, ApprovalExpiredError) as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc
        except AutomationEngineDisabledError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=exc.reason
            ) from exc

    return wrapper


__all__ = ["DEFAULT_ACTOR", "guard_automation", "request_id", "resolve_actor"]
