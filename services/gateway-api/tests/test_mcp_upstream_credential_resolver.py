from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Self
from unittest.mock import AsyncMock, MagicMock

import pytest
from gateway_api import mcp_upstream
from gateway_api import mcp_upstream_credential_resolver as credential_module
from gateway_api.mcp_federation_runtime import EndpointResolution
from gateway_api.mcp_pinned_transport import PinnedNetworkBackend
from gateway_api.mcp_upstream import (
    UpstreamCredentialResolver,
    UpstreamMcpError,
    UpstreamMcpManager,
)
from gateway_api.mcp_upstream_errors import UpstreamMcpError as CanonicalError
from gateway_api.models import SecretBlob


def make_manager() -> UpstreamMcpManager:
    return UpstreamMcpManager(public_base_url="https://gateway.example.test")


def server(binding_id: str | None = "binding-1") -> SimpleNamespace:
    return SimpleNamespace(
        id="server-1",
        owner_subject="tenant-a",
        credential_binding_id=binding_id,
        endpoint_url="https://upstream.example.test/mcp",
        version=4,
        status="online",
    )


def binding(kind: str = "service_account") -> SimpleNamespace:
    return SimpleNamespace(
        id="binding-1",
        binding_type=kind,
        status="active",
        owner_subject="tenant-a",
        secret_blob_id="secret-1",
        audience="https://upstream.example.test/resource",
        scopes=["mcp:read"],
        meta={},
        version=2,
    )


def query_database(*items: object) -> MagicMock:
    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = items
    return db


def test_reexported_resolver_and_error_preserve_identity() -> None:
    manager = make_manager()
    assert UpstreamMcpError is CanonicalError
    assert (
        mcp_upstream.UpstreamCredentialResolver
        is credential_module.UpstreamCredentialResolver
    )
    assert isinstance(manager.credentials, UpstreamCredentialResolver)


def test_server_without_binding_has_no_credential_query() -> None:
    db = MagicMock()
    result = asyncio.run(
        make_manager().credentials.headers_for_server(db, server(None))
    )
    assert result == {}
    db.query.assert_not_called()


@pytest.mark.parametrize("revoked", [True, False])
def test_unavailable_or_revoked_binding_fails_closed(revoked: bool) -> None:
    candidate = binding()
    candidate.status = "revoked" if revoked else "active"
    db = query_database(candidate if revoked else None)
    with pytest.raises(UpstreamMcpError) as raised:
        asyncio.run(make_manager().credentials.headers_for_server(db, server()))
    assert raised.value.code == "MCP_AUTH_REQUIRED"
    assert raised.value.http_status == 401


def test_missing_secret_material_fails_closed() -> None:
    db = query_database(binding(), None)
    with pytest.raises(UpstreamMcpError) as raised:
        asyncio.run(make_manager().credentials.headers_for_server(db, server()))
    assert raised.value.code == "MCP_AUTH_REQUIRED"
    assert raised.value.http_status == 401


def test_resolved_service_account_header_is_not_logged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = query_database(
        binding(),
        SimpleNamespace(ciphertext="encrypted"),
    )
    decrypt = MagicMock(
        return_value='{"mode":"header","header_name":"X-Project-Key","header_value":"test-key"}'
    )
    monkeypatch.setattr(credential_module, "decrypt_text", decrypt)
    result = asyncio.run(make_manager().credentials.headers_for_server(db, server()))
    assert result == {"X-Project-Key": "test-key"}
    decrypt.assert_called_once_with("encrypted")
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    ("material", "error"),
    [
        ({"mode": "bearer"}, "bearer token"),
        (
            {"mode": "header", "header_name": "Cookie", "header_value": "session"},
            "not permitted",
        ),
        (
            {"mode": "header", "header_name": "Bad Name", "header_value": "secret"},
            "name is invalid",
        ),
        ({"mode": "header", "header_name": "X-Name"}, "value is unavailable"),
        ({"mode": "unknown"}, "mode is invalid"),
    ],
)
def test_service_account_invalid_headers_fail_closed(
    material: dict[str, str], error: str
) -> None:
    with pytest.raises(UpstreamMcpError, match=error) as raised:
        UpstreamCredentialResolver._service_account_headers(material)
    assert raised.value.http_status == 401


def test_service_account_bearer_header_uses_original_shape() -> None:
    assert UpstreamCredentialResolver._service_account_headers(
        {"mode": "bearer", "access_token": "test-token"}
    ) == {"Authorization": "Bearer test-token"}


def test_oauth_issuer_mismatch_marks_binding_and_server_auth_required() -> None:
    manager = make_manager()
    db = MagicMock()
    attached = binding("oauth")
    attached.meta = {"oauth_issuer": "https://issuer.example.test"}
    with pytest.raises(UpstreamMcpError, match="issuer binding is invalid") as raised:
        asyncio.run(
            manager.credentials._oauth_headers(
                db,
                server(),
                attached,
                {"issuer": "https://different.example.test", "access_token": "test"},
            )
        )
    assert raised.value.code == "MCP_AUTH_REQUIRED"
    assert attached.status == "auth_required"
    db.commit.assert_called_once()


def test_oauth_refresh_without_issuer_refuses_before_network() -> None:
    manager = make_manager()
    manager.validate_endpoint = AsyncMock()
    db = MagicMock()
    attached = binding("oauth")
    with pytest.raises(UpstreamMcpError, match="issuer-bound credential") as raised:
        asyncio.run(
            manager.credentials._refresh_oauth_token(
                db, server(), attached, {"refresh_token": "test"}
            )
        )
    assert raised.value.http_status == 401
    manager.validate_endpoint.assert_not_awaited()
    db.commit.assert_called_once()


def test_oauth_refresh_updates_encrypted_material_and_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager()
    manager.validate_endpoint = AsyncMock(
        return_value=EndpointResolution(
            endpoint="https://issuer.example.test/token",
            scheme="https",
            hostname="issuer.example.test",
            port=443,
            addresses=frozenset({"93.184.216.34"}),
        )
    )
    attached = binding("oauth")
    attached.meta = {"oauth_issuer": "https://issuer.example.test"}
    target = server()
    db = MagicMock()
    encrypt = MagicMock(return_value="encrypted-new-material")
    monkeypatch.setattr(credential_module, "encrypt_text", encrypt)

    class HttpClient:
        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(
            self, endpoint: str, *, data: dict[str, str], auth: object
        ) -> object:
            assert endpoint == "https://issuer.example.test/token"
            assert data["grant_type"] == "refresh_token"
            assert data["resource"] == "https://upstream.example.test/resource"
            assert data["refresh_token"] == "test-refresh"
            assert auth is None
            return SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {
                    "access_token": "new-access",
                    "refresh_token": "new-refresh",
                    "expires_in": 600,
                },
            )

    http_factory = MagicMock(return_value=HttpClient())
    monkeypatch.setattr(credential_module.httpx, "AsyncClient", http_factory)
    material = {
        "issuer": "https://issuer.example.test",
        "refresh_token": "test-refresh",
        "token_endpoint": "https://issuer.example.test/token",
    }
    result = asyncio.run(
        manager.credentials._refresh_oauth_token(db, target, attached, material)
    )

    options = http_factory.call_args.kwargs
    assert options["trust_env"] is False
    assert options["follow_redirects"] is False
    assert isinstance(
        options["transport"]._pool._network_backend, PinnedNetworkBackend
    )
    assert result["access_token"] == "new-access"
    assert result["refresh_token"] == "new-refresh"
    assert datetime.fromisoformat(result["expires_at"]) > datetime.now(UTC)
    assert attached.status == "active"
    assert attached.version == 3
    assert target.status == "discovering"
    assert target.version == 5
    assert isinstance(db.add.call_args.args[0], SecretBlob)
    assert db.add.call_args.args[0].ciphertext == "encrypted-new-material"
    db.commit.assert_called_once()
    assert encrypt.call_count == 1
    assert manager.validate_endpoint.await_count == 2
    assert [x.kwargs["purpose"] for x in manager.validate_endpoint.await_args_list] == [
        "oauth_issuer",
        "oauth_token",
    ]
