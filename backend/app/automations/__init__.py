"""The automation subsystem: policies, trigger evaluation, actions, approvals.

Phase 6 rules, enforced in code rather than documentation:

* The engine is **disabled by default** (`AUTOMATION_ENGINE_ENABLED=false`).
* Every registered action is **simulated** and operates exclusively through
  existing NetGuard services and stored/simulated data. There is no arbitrary
  command execution: an action that is not in the registry cannot be stored,
  proposed or executed.
* **No action runs on detection.** Trigger evaluation only ever creates runs in
  `PENDING_APPROVAL`; a separate, explicit execution step performs the action,
  and only after an explicit approval.
* The lifecycle is fixed:
  ``PENDING_APPROVAL -> APPROVED -> EXECUTING -> SUCCEEDED / FAILED`` with the
  terminal branches ``REJECTED``, ``CANCELLED``, ``EXPIRED``. Transitions are
  checked against `RUN_TRANSITIONS`; anything else is a 409, not a bug.
"""

from app.automations.actions import (
    ACTIONS,
    ActionContext,
    ActionRegistration,
    get_action,
    register_action,
)
from app.automations.errors import (
    ApprovalExpiredError,
    AutomationActionError,
    AutomationEngineDisabledError,
    AutomationError,
    AutomationValidationError,
    RunTransitionError,
    UnknownActionError,
)

__all__ = [
    "ACTIONS",
    "ActionContext",
    "ActionRegistration",
    "ApprovalExpiredError",
    "AutomationActionError",
    "AutomationEngineDisabledError",
    "AutomationError",
    "AutomationValidationError",
    "RunTransitionError",
    "UnknownActionError",
    "get_action",
    "register_action",
]
