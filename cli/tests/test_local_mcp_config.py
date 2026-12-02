from __future__ import annotations

from pathlib import Path

import pytest
from gateway_cli import local_mcp, local_mcp_config


def test_runtime_compatibility_exports_share_config_identity() -> None:
    assert local_mcp.LocalMcpConfigError is local_mcp_config.LocalMcpConfigError
    assert local_mcp.LocalMcpServerConfig is local_mcp_config.LocalMcpServerConfig
    assert local_mcp.LocalMcpRootConfig is local_mcp_config.LocalMcpRootConfig
    assert local_mcp._tool_schema_hash is local_mcp_config._tool_schema_hash
    assert local_mcp._root_sync_sha256 is local_mcp_config._root_sync_sha256


def test_config_rejects_untrusted_http_destinations() -> None:
    with pytest.raises(local_mcp.LocalMcpConfigError, match="loopback-only"):
        local_mcp.LocalMcpServerConfig.from_dict(
            {
                "id": "remote-server",
                "transport": "streamable_http",
                "url": "http://192.168.10.11:8000/mcp",
            }
        )

    with pytest.raises(local_mcp.LocalMcpConfigError, match="private network"):
        local_mcp.LocalMcpServerConfig.from_dict(
            {
                "id": "public-server",
                "transport": "private_http",
                "approved_private_network": True,
                "url": "https://8.8.8.8/mcp",
            }
        )

    with pytest.raises(local_mcp.LocalMcpConfigError, match="credentials"):
        local_mcp.LocalMcpServerConfig.from_dict(
            {
                "id": "credentials",
                "transport": "streamable_http",
                "url": "http://user:password@127.0.0.1:8000/mcp",
            }
        )


def test_secret_bindings_remain_client_owned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RF050C_SECRET_VALUE", "canary-secret")
    server = local_mcp.LocalMcpServerConfig.from_dict(
        {
            "id": "local-stdio",
            "transport": "stdio",
            "command": "/bin/sh",
            "environment_bindings": {"TOKEN": "RF050C_SECRET_VALUE"},
        }
    )

    assert server.environment_bindings == {"TOKEN": "RF050C_SECRET_VALUE"}
    assert "canary-secret" not in repr(server.public_descriptor())
    assert local_mcp._resolved_bindings(server.environment_bindings) == {
        "TOKEN": "canary-secret"
    }


def test_root_config_rejects_symlink_components(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    try:
        linked.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable")

    with pytest.raises(local_mcp.LocalMcpConfigError, match="symlink"):
        local_mcp.LocalMcpRootConfig.from_dict({"path": str(linked)})


def test_root_descriptor_exposes_digest_not_path(tmp_path: Path) -> None:
    root = local_mcp.LocalMcpRootConfig.from_dict(
        {"path": str(tmp_path), "name": "Safe local root"}
    )

    descriptor = root.public_descriptor()
    assert descriptor["root_name"] == "Safe local root"
    assert descriptor["root_uri_sha256"] == root.root_uri_sha256
    assert str(tmp_path) not in repr(descriptor)
