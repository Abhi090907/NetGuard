"""Application configuration.

All runtime configuration is environment driven (12-factor). A `.env` file is
loaded when present, but real environment variables always win.

Safety note: `network_cidr` defaults to empty. Discovery refuses to run while it
is empty, which makes "do not scan something you were not given" a property of
the code rather than a matter of operator discipline.
"""

from __future__ import annotations

import ipaddress
import secrets
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENVIRONMENTS = ("development", "test", "production")


class Settings(BaseSettings):
    """Typed, validated application settings."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # --- application -------------------------------------------------------
    app_name: str = "netguard"
    app_env: Literal["development", "test", "production"] = "development"
    app_secret: str = Field(default_factory=lambda: secrets.token_urlsafe(32))
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"

    # --- database ----------------------------------------------------------
    database_url: str = "postgresql+psycopg://netguard:change_me@localhost:5432/netguard"
    db_pool_size: int = 5
    db_pool_pre_ping: bool = True
    db_echo: bool = False

    # --- discovery ---------------------------------------------------------
    # Empty by default on purpose: nothing is scanned until an authorised
    # CIDR is configured explicitly.
    network_cidr: str = ""
    # disabled  = no discovery at all
    # simulated = inventory demo from a fixture file; performs zero network I/O
    # live      = run against NETWORK_CIDR (requires an authorised private range)
    discovery_mode: Literal["disabled", "simulated", "live"] = "disabled"
    discovery_fixture: str = ""
    discovery_max_hosts: int = 1024
    nmap_path: str = "nmap"
    arp_path: str = "arp"
    scan_timeout_seconds: int = Field(default=120, ge=5, le=1800)

    # --- monitoring --------------------------------------------------------
    # disabled  = no probes at all
    # simulated = deterministic fake probe results; performs ZERO network I/O
    # live      = real ICMP/TCP/HTTP probes, limited to NETWORK_CIDR
    monitoring_mode: Literal["disabled", "simulated", "live"] = "disabled"
    # The scheduler is off by default: probes should be started deliberately, not
    # as a side effect of importing the app.
    monitoring_scheduler_enabled: bool = False
    monitor_interval_seconds: int = Field(default=60, ge=5)
    monitor_ping_count: int = Field(default=3, ge=1, le=10)
    monitor_timeout_ms: int = Field(default=1000, ge=100, le=60_000)
    # Monitor every device that has an IP even without an explicit target row.
    # Nothing is written to the database for these; they are resolved at runtime
    # and reported as `implicit` so the inventory is never silently rewritten.
    monitor_implicit_icmp: bool = True
    # Binary used by the live ICMP probe only.
    ping_path: str = "ping"

    # --- monitoring thresholds --------------------------------------------
    # Configurable, because "slow" and "lossy" are properties of the network,
    # not constants. Hardcoding them is how a monitor becomes useless on a
    # satellite link and noisy on a datacentre LAN.
    monitor_latency_warning_ms: float = Field(default=150.0, ge=1)
    monitor_packet_loss_warning_pct: float = Field(default=20.0, ge=0, le=100)
    # Consecutive failed probes before a condition is reported. One dropped
    # packet is not an outage.
    monitor_failure_threshold: int = Field(default=3, ge=1, le=20)
    # Consecutive successes needed to clear an open condition.
    monitor_recovery_threshold: int = Field(default=1, ge=1, le=20)

    # --- incidents & diagnostics ------------------------------------------
    # Incidents are only created from findings that carry at least real
    # observations; a finding with insufficient evidence never opens one.
    incidents_auto_create: bool = True
    # Automatic resolution when an investigation finds no active evidence for a
    # live incident. Off means every incident needs a human to close it.
    incidents_auto_resolve: bool = True
    # Default look-back for an investigation when the caller does not say.
    diagnostics_window_seconds: int = Field(default=3600, ge=300, le=604_800)
    # How many measurements a statistical claim needs before it may be made at
    # all. Below this, the engine reports `insufficient` rather than guessing.
    diagnostics_min_observations: int = Field(default=3, ge=1, le=100)
    # Healthy<->unhealthy transitions within the window before connectivity is
    # called intermittent.
    diagnostics_flap_threshold: int = Field(default=3, ge=2, le=100)
    # Two devices are "simultaneously" failing when their failure timestamps are
    # within this many seconds of each other.
    diagnostics_correlation_window_seconds: int = Field(default=120, ge=5, le=3600)
    # Distinct devices needed before a shared-network hypothesis is raised.
    diagnostics_correlation_min_devices: int = Field(default=2, ge=2, le=50)

    # --- integrations (declared, not yet wired) ---------------------------
    home_assistant_url: str = ""
    home_assistant_token: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # --- automation (Phase 6) ---------------------------------------------
    # The automation engine is OFF by default. Enabling it only activates
    # *proposal* of predefined, simulated actions against enabled policies;
    # nothing executes without an explicit approval AND an explicit execution
    # call. External channels are never used in Phase 6.
    automation_engine_enabled: bool = False
    # How long an approval request stays open before it is EXPIRED.
    automation_approval_ttl_seconds: int = Field(default=900, ge=60, le=86_400)

    # --- http --------------------------------------------------------------
    # Declared as a plain string because pydantic-settings tries to JSON-decode
    # list fields from the environment, which makes `a,b` a hard failure.
    # `cors_origins` below exposes the parsed form.
    cors_origins_raw: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        level = value.upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if level not in allowed:
            raise ValueError(f"log_level must be one of {sorted(allowed)}, got {value!r}")
        return level

    @field_validator("network_cidr")
    @classmethod
    def _validate_cidr(cls, value: str) -> str:
        if not value:
            return ""
        try:
            network = ipaddress.ip_network(value, strict=False)
        except ValueError as exc:
            raise ValueError(f"network_cidr is not a valid CIDR: {value!r}") from exc
        if not network.is_private:
            raise ValueError(
                f"network_cidr must be a private range, refusing public range {network}"
            )
        return str(network)

    @model_validator(mode="after")
    def _guard_production_secrets(self) -> Settings:
        if self.app_env == "production" and self.app_secret.startswith("dev-"):
            raise ValueError("app_secret must be set to a real secret in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def cors_origins(self) -> list[str]:
        """Browser origins permitted to call the API, parsed from a CSV string."""
        return [origin.strip() for origin in self.cors_origins_raw.split(",") if origin.strip()]

    @property
    def discovery_ready(self) -> bool:
        """True only when an authorised CIDR has been supplied."""
        return bool(self.network_cidr)

    @property
    def discovery_blocker(self) -> str | None:
        """Why discovery cannot run right now, or None if it can.

        Returned as a sentence so it can be surfaced to the operator verbatim
        instead of being re-derived (and possibly re-worded incorrectly) at the
        API layer.
        """
        if self.discovery_mode == "disabled":
            return (
                "discovery is disabled; set DISCOVERY_MODE to 'simulated' for fixture "
                "data or 'live' to scan an authorised network"
            )
        if self.discovery_mode == "live" and not self.network_cidr:
            return (
                "live discovery requires an authorised NETWORK_CIDR; refusing to scan "
                "a network that has not been explicitly declared"
            )
        return None

    @property
    def discovery_allowed(self) -> bool:
        return self.discovery_blocker is None

    @property
    def is_simulated_discovery(self) -> bool:
        """True when discovery is running from fixtures rather than the network."""
        return self.discovery_mode == "simulated"

    @property
    def monitoring_blocker(self) -> str | None:
        """Why monitoring cannot run right now, or None if it can.

        Mirrors `discovery_blocker`: the reason is produced once, in the layer
        that owns the rule, and surfaced verbatim by the API.
        """
        if self.monitoring_mode == "disabled":
            return (
                "monitoring is disabled; set MONITORING_MODE to 'simulated' for fake "
                "probe results or 'live' to probe an authorised network"
            )
        if self.monitoring_mode == "live" and not self.network_cidr:
            return (
                "live monitoring requires an authorised NETWORK_CIDR; refusing to probe "
                "addresses that have not been explicitly declared"
            )
        return None

    @property
    def monitoring_allowed(self) -> bool:
        return self.monitoring_blocker is None

    @property
    def is_simulated_monitoring(self) -> bool:
        """True when probes are simulated rather than real.

        Everything that decides "may this touch the network?" reads this property
        instead of comparing strings at call sites.
        """
        return self.monitoring_mode == "simulated"

    @property
    def automation_blocker(self) -> str | None:
        """Why the automation engine is not active, or None if it is.

        Like `monitoring_blocker`, the refusal reason is produced once here and
        surfaced verbatim by the API so the UI never re-words a safety rule.
        """
        if not self.automation_engine_enabled:
            return (
                "automation engine is disabled; set AUTOMATION_ENGINE_ENABLED=true to "
                "let enabled policies propose actions (approval and explicit "
                "execution are still required for every action)"
            )
        return None

    @property
    def automation_allowed(self) -> bool:
        return self.automation_blocker is None

    @property
    def database_url_safe(self) -> str:
        """Database URL with credentials stripped, safe to log."""
        url = self.database_url
        if "@" not in url:
            return url
        scheme, _, rest = url.partition("://")
        _, _, host_part = rest.rpartition("@")
        return f"{scheme}://***@{host_part}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    return Settings()
