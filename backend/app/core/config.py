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
    discovery_enabled: bool = False
    discovery_max_hosts: int = 1024

    # --- monitoring --------------------------------------------------------
    scan_interval_seconds: int = Field(default=300, ge=10)
    monitor_interval_seconds: int = Field(default=60, ge=5)
    monitor_ping_count: int = Field(default=3, ge=1, le=10)
    monitor_ping_timeout_ms: int = Field(default=1000, ge=100, le=10_000)

    # --- integrations (declared, not yet wired) ---------------------------
    home_assistant_url: str = ""
    home_assistant_token: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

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
