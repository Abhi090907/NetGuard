"""Configuration validation tests.

These encode the safety rules that keep NetGuard from scanning something it was
not authorised to scan.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_discovery_is_disabled_when_no_cidr_is_configured() -> None:
    """The default must be 'scan nothing', not 'scan whatever is nearby'."""
    settings = _settings()

    assert settings.network_cidr == ""
    assert settings.discovery_ready is False


def test_private_cidr_is_accepted_and_normalised() -> None:
    settings = _settings(network_cidr="192.168.1.37/24")

    # Host bits are cleared: 192.168.1.37/24 becomes the network 192.168.1.0/24.
    assert settings.network_cidr == "192.168.1.0/24"
    assert settings.discovery_ready is True


def test_public_cidr_is_rejected() -> None:
    """Refusing public ranges is a guard rail, not a preference."""
    with pytest.raises(ValidationError, match="must be a private range"):
        _settings(network_cidr="8.8.8.0/24")


def test_malformed_cidr_is_rejected() -> None:
    with pytest.raises(ValidationError, match="not a valid CIDR"):
        _settings(network_cidr="192.168.1.0/99")


def test_log_level_is_normalised_and_validated() -> None:
    assert _settings(log_level="debug").log_level == "DEBUG"

    with pytest.raises(ValidationError, match="log_level must be one of"):
        _settings(log_level="verbose")


def test_database_url_is_masked_for_logging() -> None:
    settings = _settings(database_url="postgresql+psycopg://netguard:s3cret@db:5432/netguard")

    masked = settings.database_url_safe
    assert "s3cret" not in masked
    assert masked == "postgresql+psycopg://***@db:5432/netguard"


def test_database_url_without_credentials_is_unchanged_for_logging() -> None:
    settings = _settings(database_url="sqlite:///./local.db")
    assert settings.database_url_safe == "sqlite:///./local.db"


def test_production_requires_a_real_secret() -> None:
    with pytest.raises(ValidationError, match="app_secret must be set"):
        _settings(app_env="production", app_secret="dev-insecure-change-me")

    settings = _settings(app_env="production", app_secret="a-real-secret-value")
    assert settings.is_production is True


def test_interval_bounds_are_enforced() -> None:
    with pytest.raises(ValidationError):
        _settings(monitor_interval_seconds=1)  # below the 5s floor
    with pytest.raises(ValidationError):
        _settings(monitor_ping_count=50)  # above the 10 probe ceiling
