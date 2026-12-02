from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy.orm import Session

from .crypto import decrypt_text, encrypt_text
from .mcp_pinned_transport import pinned_oauth_client
from .mcp_upstream_errors import UpstreamMcpError
from .models import McpCredentialBinding, McpServer, SecretBlob, utcnow

if TYPE_CHECKING:
    from .mcp_upstream import UpstreamMcpManager


_FORBIDDEN_FORWARD_HEADERS = {
    "connection",
    "content-length",
    "cookie",
    "host",
    "proxy-authorization",
    "transfer-encoding",
}
_HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,119}$")


class UpstreamCredentialResolver:
    def __init__(self, manager: UpstreamMcpManager) -> None:
        self.manager = manager

    async def headers_for_server(
        self, db: Session, server: McpServer
    ) -> dict[str, str]:
        binding_id = server.credential_binding_id
        if not binding_id:
            return {}
        binding = (
            db.query(McpCredentialBinding)
            .filter(
                McpCredentialBinding.id == binding_id,
                McpCredentialBinding.owner_subject == server.owner_subject,
            )
            .first()
        )
        if binding is None or binding.status == "revoked":
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "The upstream credential binding is unavailable",
                http_status=401,
            )
        if not binding.secret_blob_id:
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "The upstream credential binding has no backend secret",
                http_status=401,
            )
        secret = (
            db.query(SecretBlob)
            .filter(
                SecretBlob.id == binding.secret_blob_id,
                SecretBlob.owner_subject == server.owner_subject,
            )
            .first()
        )
        if secret is None:
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "The upstream credential material is unavailable",
                http_status=401,
            )
        try:
            material = json.loads(decrypt_text(secret.ciphertext))
        except Exception as exc:
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "The upstream credential material cannot be decrypted",
                http_status=401,
            ) from exc
        if not isinstance(material, dict):
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "The upstream credential material is invalid",
                http_status=401,
            )
        if binding.binding_type == "oauth":
            return await self._oauth_headers(db, server, binding, material)
        if binding.binding_type == "service_account":
            return self._service_account_headers(material)
        raise UpstreamMcpError(
            "MCP_AUTH_REQUIRED",
            "Unsupported upstream credential binding type",
            http_status=401,
        )

    async def _oauth_headers(
        self,
        db: Session,
        server: McpServer,
        binding: McpCredentialBinding,
        material: dict[str, Any],
    ) -> dict[str, str]:
        audience = str(binding.audience or "")
        if not audience:
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "OAuth upstream credentials require an explicit resource audience",
                http_status=401,
            )
        self.manager.validate_resource_audience(server.endpoint_url or "", audience)
        binding_issuer = (binding.meta or {}).get("oauth_issuer")
        material_issuer = material.get("issuer")
        issuer_stamps = (
            isinstance(binding_issuer, str) and bool(binding_issuer),
            isinstance(material_issuer, str) and bool(material_issuer),
        )
        if issuer_stamps[0] != issuer_stamps[1] or (
            issuer_stamps[0] and binding_issuer != material_issuer
        ):
            self._mark_auth_required(db, server, binding)
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "OAuth credential issuer binding is invalid; re-authorization required",
                http_status=401,
            )
        access_token = material.get("access_token")
        expires_at = _parse_datetime(material.get("expires_at"))
        refresh_needed = not access_token or (
            expires_at is not None
            and expires_at <= datetime.now(UTC) + timedelta(seconds=30)
        )
        if refresh_needed:
            material = await self._refresh_oauth_token(db, server, binding, material)
            access_token = material.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "OAuth access token is unavailable",
                http_status=401,
            )
        return {"Authorization": f"Bearer {access_token}"}

    async def _refresh_oauth_token(
        self,
        db: Session,
        server: McpServer,
        binding: McpCredentialBinding,
        material: dict[str, Any],
    ) -> dict[str, Any]:
        binding_issuer = (binding.meta or {}).get("oauth_issuer")
        material_issuer = material.get("issuer")
        if (
            not isinstance(binding_issuer, str)
            or not binding_issuer
            or not isinstance(material_issuer, str)
            or not material_issuer
            or binding_issuer != material_issuer
        ):
            self._mark_auth_required(db, server, binding)
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "OAuth refresh requires an issuer-bound credential; re-authorization required",
                http_status=401,
            )
        await self.manager.validate_endpoint(binding_issuer, purpose="oauth_issuer")
        refresh_token = material.get("refresh_token")
        token_endpoint = material.get("token_endpoint")
        if not isinstance(refresh_token, str) or not refresh_token:
            self._mark_auth_required(db, server, binding)
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "OAuth token expired and no refresh token is available",
                http_status=401,
            )
        if not isinstance(token_endpoint, str) or not token_endpoint:
            self._mark_auth_required(db, server, binding)
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "OAuth token endpoint is unavailable",
                http_status=401,
            )
        token_resolution = await self.manager.validate_endpoint(
            token_endpoint, purpose="oauth_token"
        )
        data: dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "resource": str(binding.audience),
        }
        if binding.scopes:
            data["scope"] = " ".join(binding.scopes)
        client_id = material.get("client_id")
        client_secret = material.get("client_secret")
        if isinstance(client_id, str) and client_id:
            data["client_id"] = client_id
        auth = None
        if isinstance(client_id, str) and client_id and isinstance(client_secret, str):
            auth = httpx.BasicAuth(client_id, client_secret)
        try:
            async with pinned_oauth_client(
                token_resolution,
                token_endpoint,
                timeout=self.manager.connect_timeout_seconds,
            ) as client:
                response = await client.post(token_endpoint, data=data, auth=auth)
            if response.status_code in {400, 401, 403}:
                self._mark_auth_required(db, server, binding)
                raise UpstreamMcpError(
                    "MCP_AUTH_REQUIRED",
                    "OAuth token refresh was rejected",
                    http_status=401,
                )
            response.raise_for_status()
            payload = response.json()
        except UpstreamMcpError:
            raise
        except Exception as exc:
            raise UpstreamMcpError(
                "MCP_SERVER_OFFLINE",
                "OAuth token endpoint is unavailable",
                retryable=True,
            ) from exc
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "OAuth token response did not contain an access token",
                http_status=401,
            )
        updated = dict(material)
        updated["access_token"] = token
        if isinstance(payload.get("refresh_token"), str):
            updated["refresh_token"] = payload["refresh_token"]
        expires_in = payload.get("expires_in")
        if isinstance(expires_in, (int, float)):
            updated["expires_at"] = (
                datetime.now(UTC) + timedelta(seconds=float(expires_in))
            ).isoformat()
        new_secret = SecretBlob(
            id=str(uuid.uuid4()),
            owner_subject=server.owner_subject,
            kind="mcp_oauth",
            ciphertext=encrypt_text(json.dumps(updated, separators=(",", ":"))),
        )
        db.add(new_secret)
        binding.secret_blob_id = new_secret.id
        binding.status = "active"
        binding.version += 1
        binding.rotated_at = utcnow()
        binding.updated_at = utcnow()
        server.status = "discovering"
        server.version += 1
        server.updated_at = utcnow()
        db.commit()
        return updated

    @staticmethod
    def _service_account_headers(material: dict[str, Any]) -> dict[str, str]:
        mode = material.get("mode")
        if mode == "bearer":
            token = material.get("access_token")
            if not isinstance(token, str) or not token:
                raise UpstreamMcpError(
                    "MCP_AUTH_REQUIRED",
                    "Service-account bearer token is unavailable",
                    http_status=401,
                )
            return {"Authorization": f"Bearer {token}"}
        if mode == "header":
            name = material.get("header_name")
            value = material.get("header_value")
            if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
                raise UpstreamMcpError(
                    "MCP_AUTH_REQUIRED",
                    "Service-account header name is invalid",
                    http_status=401,
                )
            if name.lower() in _FORBIDDEN_FORWARD_HEADERS:
                raise UpstreamMcpError(
                    "MCP_AUTH_REQUIRED",
                    "Service-account header is not permitted",
                    http_status=401,
                )
            if not isinstance(value, str) or not value:
                raise UpstreamMcpError(
                    "MCP_AUTH_REQUIRED",
                    "Service-account header value is unavailable",
                    http_status=401,
                )
            return {name: value}
        raise UpstreamMcpError(
            "MCP_AUTH_REQUIRED",
            "Service-account credential mode is invalid",
            http_status=401,
        )

    @staticmethod
    def _mark_auth_required(
        db: Session, server: McpServer, binding: McpCredentialBinding
    ) -> None:
        binding.status = "auth_required"
        binding.updated_at = utcnow()
        server.status = "auth_required"
        server.version += 1
        server.updated_at = utcnow()
        db.commit()


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
