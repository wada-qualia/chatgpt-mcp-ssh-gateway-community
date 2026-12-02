from __future__ import annotations

from pathlib import Path

import pytest
from gateway_api.config import Settings

from scripts.community_entrypoint import (
    CommunityConfigurationError,
    validate_community_settings,
)


def community_settings(**overrides):
    values = {
        "gateway_dev_auth": False,
        "gateway_docker_enabled": False,
        "gateway_ssh_known_hosts_policy": "reject",
        "gateway_ssh_command_profile_default": "restricted",
        "gateway_mcp_federation_writes_paused": True,
        "gateway_jwt_secret": "".join(chr(i) for i in range(65, 91)) * 2,
        "keycloak_issuer": "https://identity.example.invalid/realms/gateway",
        "keycloak_client_id": "gateway-test-client",
        "keycloak_client_secret": "synthetic-fixture-only",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_restricted_community_profile_accepts_explicit_safe_settings():
    validate_community_settings(community_settings())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("gateway_dev_auth", True),
        ("gateway_docker_enabled", True),
        ("gateway_ssh_known_hosts_policy", "accept-new"),
        ("gateway_ssh_command_profile_default", "unrestricted"),
        ("gateway_jwt_secret", "short"),
        ("keycloak_issuer", "http://identity.example.invalid/realms/gateway"),
        ("keycloak_client_secret", ""),
        ("keycloak_client_secret", Settings.model_fields["keycloak_client_secret"].default),
        ("public_base_url", "http://gateway.example.invalid"),
        ("public_base_url", "https://gateway.example.invalid/?query=1"),
        ("gateway_mcp_upstream_allow_private_networks", True),
        ("gateway_mcp_upstream_allow_insecure_http", True),
        ("gateway_mcp_trusted_internal_endpoints", "https://example.invalid"),
        ("gateway_mcp_federation_writes_paused", False),
        ("gateway_agent_allow_unverified_git_context", True),
        ("gateway_lup_enabled", True),
        ("gateway_lup_mcp_traffic_enabled", True),
        ("gateway_affine_approval_projection_enabled", True),
        ("gateway_autonomy_enabled", True),
    ],
)
def test_community_profile_rejects_unsafe_settings(field, value):
    with pytest.raises(CommunityConfigurationError, match=field):
        validate_community_settings(community_settings(**{field: value}))


def test_community_stage_precedes_private_vendor_installation():
    root = Path(__file__).resolve().parents[3]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    community = dockerfile
    assert "FROM runtime-common AS community" in community
    assert "COPY vendor/" not in community
    assert "COPY deploy/gateway_known_hosts" not in community
    assert "community_entrypoint.py" in community
    assert "GATEWAY_DEV_AUTH=false" in community
    assert "FROM runtime-base AS production" not in community


def test_community_compose_requires_successful_migration_before_startup():
    import yaml

    root = Path(__file__).resolve().parents[3]
    services = yaml.safe_load((root / "compose.community.yaml").read_text(encoding="utf-8"))["services"]
    migration = services["migrate"]
    gateway = services["gateway"]
    assert migration["command"] == ["python", "-m", "gateway_api.schema_migrations", "upgrade"]
    assert migration["restart"] == "no"
    assert migration["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert gateway["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert migration["environment"] == gateway["environment"]
    assert migration["build"] == gateway["build"]
    assert "community-data:/data" in migration["volumes"]
    assert "community-data:/data" in gateway["volumes"]
    assert "ports" not in migration
