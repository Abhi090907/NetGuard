"""External notification provider interfaces.

Phase 6 declares the boundary but does not cross it: `REGISTERED_PROVIDERS`
is deliberately empty, so `fan_out()` sends nothing outside the machine and
records that no-op. Phase 7 wires real providers (SMTP, Telegram bot, HTTP
webhook) by implementing `NotificationProvider` and registering an instance
here — nothing else in the codebase calls a provider directly, which is what
keeps "who may send externally, and with what" a single auditable decision.

Security rules for any future provider, stated here so they are reviewed
before implementation:

* Configuration comes from `Settings`; values are never logged or returned by
  the status endpoint (status reports *that* a token exists, never the token).
* URLs/hosts are validated before use; credentials travel only in request
  headers or bodies to the declared endpoint.
* Failures are returned as `ProviderDelivery` values and stored on the
  notification row, so a broken provider is visible instead of silent.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Protocol, runtime_checkable

from app.core.config import Settings
from app.models import NotificationCategory, Severity


@dataclass(frozen=True)
class ProviderDelivery:
    """Outcome of attempting (or skipping) delivery to one provider."""

    provider: str
    attempted: bool
    delivered: bool
    reason: str | None = None


@runtime_checkable
class NotificationProvider(Protocol):
    """What email/telegram/webhook providers must implement in Phase 7."""

    name: str

    def send(
        self,
        *,
        severity: Severity,
        category: NotificationCategory,
        title: str,
        body: str,
        details: dict[str, Any],
    ) -> ProviderDelivery: ...


#: External providers registered in this phase: none.
#:
#: Deliberately empty — see the module docstring. A provider appearing here
#: means someone implemented the protocol AND wired it with configuration;
#: both are reviewable, and `fan_out` is the only call site.
REGISTERED_PROVIDERS: list[NotificationProvider] = []


def provider_status(settings: Settings) -> list[dict[str, Any]]:
    """Honest inventory for the Integrations page.

    Never claims a channel is connected when it is not. `configured` reflects
    what the environment supplies; `enabled` reflects whether Phase 6 would
    actually send through it (never, for external channels).
    """
    telegram_credentials = bool(settings.telegram_bot_token and settings.telegram_chat_id)

    return [
        {
            "provider": "in_app",
            "kind": "In-app notification center",
            "configured": True,
            "enabled": True,
            "status": "active",
            "detail": (
                "The dashboard's notification center. The only active channel in "
                "Phase 6; every generated notification lands here."
            ),
        },
        {
            "provider": "email",
            "kind": "SMTP email",
            "configured": False,
            "enabled": False,
            "status": "not_configured",
            "detail": (
                "Interface declared (NotificationProvider). No SMTP endpoint is "
                "configured and Phase 6 sends nothing by email."
            ),
        },
        {
            "provider": "telegram",
            "kind": "Telegram bot",
            "configured": telegram_credentials,
            "enabled": False,
            "status": "disabled",
            "detail": (
                "Credentials are present in the environment, but the Phase 6 "
                "provider is not wired up: no messages are sent."
                if telegram_credentials
                else "No bot token or chat id configured; the Phase 6 provider "
                "is not wired up."
            ),
        },
        {
            "provider": "webhook",
            "kind": "Generic HTTP webhook",
            "configured": False,
            "enabled": False,
            "status": "not_configured",
            "detail": (
                "No webhook endpoint declared. A Phase 7 implementation must "
                "validate the URL scheme/host and never include secrets in the payload."
            ),
        },
    ]


def fan_out(
    *,
    severity: Severity,
    category: NotificationCategory,
    title: str,
    body: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    """Deliver to every registered (and enabled) external provider.

    In Phase 6 the list is empty, so this returns a documented no-op. The
    result is stored on the notification's `details["delivery"]`, which is
    how the UI shows "delivered to nothing — no provider configured".
    """
    deliveries: list[ProviderDelivery] = []
    for provider in REGISTERED_PROVIDERS:
        try:
            deliveries.append(
                provider.send(
                    severity=severity,
                    category=category,
                    title=title,
                    body=body,
                    details=details,
                )
            )
        except Exception as exc:  # noqa: BLE001 - one broken provider must not kill the rest
            deliveries.append(
                ProviderDelivery(
                    provider=getattr(provider, "name", "unknown"),
                    attempted=True,
                    delivered=False,
                    reason=f"{type(exc).__name__}: {exc}",
                )
            )

    return {
        "providers_attempted": len(deliveries),
        "delivered": sum(1 for delivery in deliveries if delivery.delivered),
        "deliveries": [asdict(delivery) for delivery in deliveries],
        "note": (
            "no external provider configured; in-app notification only"
            if not deliveries
            else None
        ),
    }


__all__ = [
    "NotificationProvider",
    "ProviderDelivery",
    "REGISTERED_PROVIDERS",
    "fan_out",
    "provider_status",
]
