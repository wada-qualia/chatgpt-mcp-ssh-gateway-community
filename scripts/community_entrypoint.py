from __future__ import annotations

import os
import sys
from urllib.parse import urlsplit

from gateway_api.config import Settings
from pydantic import ValidationError


class CommunityConfigurationError(ValueError):
    pass


def validate_community_settings(settings: Settings) -> None:
    unsafe_flags = (
        "gateway_dev_auth",
        "gateway_docker_enabled",
        "gateway_agent_allow_unverified_git_context",
        "gateway_mcp_upstream_allow_private_networks",
        "gateway_mcp_upstream_allow_insecure_http",
        "gateway_lup_enabled",
        "gateway_lup_mcp_traffic_enabled",
        "gateway_affine_approval_projection_enabled",
        "gateway_affine_approval_vote_bridge_enabled",
        "gateway_autonomy_enabled",
        "gateway_research_persistent_writes_enabled",
        "gateway_research_unattended_approval_enabled",
        "gateway_prompt_registry_enabled",
        "gateway_cold_history_enabled",
    )
    violations = [name for name in unsafe_flags if getattr(settings, name)]
    if settings.gateway_mcp_trusted_internal_endpoints.strip():
        violations.append("gateway_mcp_trusted_internal_endpoints")
    if not settings.gateway_mcp_federation_writes_paused:
        violations.append("gateway_mcp_federation_writes_paused")
    if settings.gateway_ssh_known_hosts_policy != "reject":
        violations.append("gateway_ssh_known_hosts_policy")
    if settings.ssh_command_profile_default != "restricted":
        violations.append("gateway_ssh_command_profile_default")
    secret = settings.gateway_jwt_secret
    if (
        len(secret.encode("utf-8")) < 32
        or secret == Settings.model_fields["gateway_jwt_secret"].default
        or len(set(secret)) < 12
    ):
        violations.append("gateway_jwt_secret")
    try:
        issuer = urlsplit(settings.keycloak_issuer)
        if (
            issuer.scheme != "https"
            or not issuer.hostname
            or issuer.username is not None
            or issuer.password is not None
            or issuer.query
            or issuer.fragment
            or (issuer.port is not None and issuer.port < 1)
        ):
            violations.append("keycloak_issuer")
    except ValueError:
        violations.append("keycloak_issuer")
    if not settings.keycloak_client_id.strip():
        violations.append("keycloak_client_id")
    if (
        not settings.keycloak_client_secret.strip()
        or settings.keycloak_client_secret == Settings.model_fields["keycloak_client_secret"].default
    ):
        violations.append("keycloak_client_secret")
    try:
        base = urlsplit(settings.public_base_url)
        if (
            not base.hostname
            or base.username is not None
            or base.password is not None
            or base.query
            or base.fragment
            or (base.port is not None and base.port < 1)
            or not (
                base.scheme == "https"
                or (base.scheme == "http" and base.hostname in {"localhost", "127.0.0.1", "::1"})
            )
        ):
            violations.append("public_base_url")
    except ValueError:
        violations.append("public_base_url")
    if violations:
        raise CommunityConfigurationError(
            "Unsafe or missing community settings: " + ", ".join(violations)
        )


def main() -> int:
    try:
        validate_community_settings(Settings())
    except CommunityConfigurationError as error:
        print(str(error), file=sys.stderr)
        return 78
    except (ValidationError, ValueError):
        print("Community settings validation failed", file=sys.stderr)
        return 78
    command = sys.argv[1:] or [
        "uvicorn", "gateway_api.main:app", "--host", "0.0.0.0",
        "--port", "8000", "--no-access-log",
    ]
    os.execvp(command[0], command)
    return 70


if __name__ == "__main__":
    sys.exit(main())
