"""Automation-specific exceptions.

Each exception maps to a stable HTTP status at the API layer:

* `AutomationEngineDisabledError`   -> 409 (configuration refuses the operation)
* `UnknownActionError`              -> 422 (invalid policy reference)
* `AutomationValidationError`       -> 422 (invalid trigger/config/parameter)
* `RunTransitionError`              -> 409 (lifecycle violation, e.g. double
                                         approval, executing an expired run)
* `ApprovalExpiredError`            -> 409 (the approval window closed)
* `AutomationActionError`           -> 502 (the action itself refused/failed at
                                         runtime; the run is recorded FAILED)
"""

from __future__ import annotations

from app.models.enums import RunStatus


class AutomationError(Exception):
    """Base class for everything the automation subsystem refuses."""


class AutomationEngineDisabledError(AutomationError):
    """The engine (or a precondition such as monitoring) is switched off."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class UnknownActionError(AutomationError):
    """A policy references an action type that is not registered."""

    def __init__(self, action_type: str) -> None:
        super().__init__(
            f"action type '{action_type}' is not registered; "
            f"registered actions: see GET /api/v1/automations/actions"
        )
        self.action_type = action_type


class AutomationValidationError(AutomationError):
    """A policy, trigger or action configuration is not valid."""


class RunTransitionError(AutomationError):
    """A lifecycle transition that is not allowed from the current status."""

    def __init__(self, current: RunStatus, target: RunStatus, reason: str) -> None:
        super().__init__(reason)
        self.current = current
        self.target = target


class ApprovalExpiredError(AutomationError):
    """The approval window closed before a decision (or execution) happened."""

    def __init__(self, expires_at: object) -> None:
        super().__init__(
            f"approval expired at {expires_at}; create a new automation request"
        )
        self.expires_at = expires_at


class RunNotFoundError(AutomationError):
    """No automation run exists with that id. Maps to 404 at the API layer."""

    def __init__(self, run_id: object) -> None:
        super().__init__(f"automation run {run_id} not found")
        self.run_id = run_id


class AutomationActionError(AutomationError):
    """An action refused or failed while executing.

    The run is recorded with status FAILED and the reason surfaced here; this
    is an expected operational outcome, not a server bug.
    """
