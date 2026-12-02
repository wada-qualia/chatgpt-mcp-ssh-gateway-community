from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp import types

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,119}$")


class LocalMcpConfigError(RuntimeError):
    pass


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode()).hexdigest()


def _model_json(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True, exclude_none=True)
    return value


def _tool_descriptor(tool: types.Tool) -> dict[str, Any]:
    return {
        "input": dict(tool.input_schema or {}),
        "output": dict(tool.output_schema) if tool.output_schema else None,
        "title": getattr(tool, "title", None),
        "description": tool.description or "",
        "annotations": _model_json(tool.annotations) or {},
        "icons": [_model_json(item) for item in (getattr(tool, "icons", None) or [])],
        "execution": _model_json(getattr(tool, "execution", None)) or {},
        "component_meta": dict(getattr(tool, "meta", None) or {}),
    }


def _tool_schema_hash(tool: types.Tool) -> str:
    return _sha256_json(_tool_descriptor(tool))


def _identifier(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if not _ID.fullmatch(text):
        raise LocalMcpConfigError(f"{name} must be a stable identifier")
    return text


def _binding_map(value: Any, name: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 100:
        raise LocalMcpConfigError(f"{name} must be a bounded object")
    result: dict[str, str] = {}
    for target, source in value.items():
        target_text = str(target)
        source_text = str(source)
        if name == "environment_bindings":
            if not _ENV_NAME.fullmatch(target_text):
                raise LocalMcpConfigError("Invalid child environment variable name")
        elif not _HEADER_NAME.fullmatch(target_text):
            raise LocalMcpConfigError("Invalid HTTP header name")
        if not _ENV_NAME.fullmatch(source_text):
            raise LocalMcpConfigError(
                "Secret binding must name a local environment variable"
            )
        result[target_text] = source_text
    return result


def _resolved_bindings(bindings: dict[str, str]) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for target, source in bindings.items():
        value = os.environ.get(source)
        if value is None:
            raise LocalMcpConfigError(
                f"Required local environment variable is missing: {source}"
            )
        resolved[target] = value
    return resolved


def _validated_http_url(value: Any, *, private: bool) -> str:
    url = str(value or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise LocalMcpConfigError("Local MCP URL must be absolute HTTP or HTTPS")
    if parsed.username or parsed.password or parsed.fragment:
        raise LocalMcpConfigError(
            "Local MCP URL must not contain credentials or fragments"
        )
    hostname = parsed.hostname.casefold()
    if hostname == "localhost":
        return url
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError as exc:
        raise LocalMcpConfigError(
            "Local/private MCP endpoints must use localhost or a literal IP address"
        ) from exc
    if private:
        if not (address.is_private or address.is_loopback or address.is_link_local):
            raise LocalMcpConfigError(
                "private_http endpoint is not on a private network"
            )
    elif not address.is_loopback:
        raise LocalMcpConfigError(
            "streamable_http local endpoints must be loopback-only"
        )
    return url


def _path_has_link_component(path: Path) -> bool:
    for candidate in (path, *path.parents):
        try:
            if candidate.is_symlink():
                return True
            is_junction = getattr(candidate, "is_junction", None)
            if callable(is_junction) and is_junction():
                return True
        except OSError:
            return True
    return False


@dataclass(frozen=True, slots=True)
class LocalMcpRootConfig:
    uri: str
    root_uri_sha256: str
    root_name: str

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LocalMcpRootConfig:
        extra = set(raw).difference({"path", "name"})
        if extra:
            raise LocalMcpConfigError(
                f"Unsupported local MCP root fields: {sorted(extra)}"
            )
        path_value = raw.get("path")
        if not isinstance(path_value, str) or not path_value.strip():
            raise LocalMcpConfigError("Local MCP root path must be an absolute directory")
        path = Path(path_value)
        if not path.is_absolute() or ".." in path.parts:
            raise LocalMcpConfigError(
                "Local MCP root path must be absolute and must not contain traversal"
            )
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise LocalMcpConfigError("Local MCP root path does not exist") from exc
        if not resolved.is_dir():
            raise LocalMcpConfigError("Local MCP root path must be a directory")
        if _path_has_link_component(path):
            raise LocalMcpConfigError(
                "Local MCP root path must not contain symlink or junction components"
            )
        name = " ".join(str(raw.get("name") or "root").split())[:120]
        if not name or any(character in name for character in ("/", "\\", "\x00")):
            raise LocalMcpConfigError("Local MCP root name is invalid")
        uri = resolved.as_uri()
        return cls(
            uri=uri,
            root_uri_sha256=hashlib.sha256(uri.encode("utf-8")).hexdigest(),
            root_name=name,
        )

    def public_descriptor(self) -> dict[str, str]:
        return {
            "root_uri_sha256": self.root_uri_sha256,
            "root_uri_hint": f"local-root:{self.root_uri_sha256[:12]}",
            "root_name": self.root_name,
        }


def _root_sync_sha256(*, policy_generation: int, roots: list[dict[str, Any]]) -> str:
    return _sha256_json(
        {
            "policy_generation": policy_generation,
            "roots": sorted(roots, key=lambda item: str(item["root_uri_sha256"])),
        }
    )


@dataclass(frozen=True)
class LocalMcpServerConfig:
    local_server_id: str
    display_name: str
    transport: str
    command: str | None = None
    args: tuple[str, ...] = ()
    cwd: str | None = None
    environment_bindings: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    header_bindings: dict[str, str] = field(default_factory=dict)
    approved_private_network: bool = False
    call_timeout_seconds: float = 30.0
    roots: tuple[LocalMcpRootConfig, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LocalMcpServerConfig:
        allowed = {
            "id",
            "display_name",
            "transport",
            "command",
            "args",
            "cwd",
            "environment_bindings",
            "url",
            "header_bindings",
            "approved_private_network",
            "call_timeout_seconds",
            "roots",
        }
        extra = set(raw).difference(allowed)
        if extra:
            raise LocalMcpConfigError(
                f"Unsupported local MCP configuration fields: {sorted(extra)}"
            )
        local_server_id = _identifier(raw.get("id"), "server id")
        display_name = " ".join(
            str(raw.get("display_name") or local_server_id).split()
        )[:180]
        transport = str(raw.get("transport", ""))
        timeout = float(raw.get("call_timeout_seconds", 30.0))
        if not 0.1 <= timeout <= 3600:
            raise LocalMcpConfigError(
                "call_timeout_seconds is outside the allowed range"
            )
        env = _binding_map(raw.get("environment_bindings"), "environment_bindings")
        headers = _binding_map(raw.get("header_bindings"), "header_bindings")
        root_values = raw.get("roots", [])
        if not isinstance(root_values, list) or len(root_values) > 64:
            raise LocalMcpConfigError("Local MCP roots must be a bounded list")
        if not all(isinstance(item, dict) for item in root_values):
            raise LocalMcpConfigError("Every local MCP root must be an object")
        roots = tuple(LocalMcpRootConfig.from_dict(item) for item in root_values)
        root_hashes = [item.root_uri_sha256 for item in roots]
        if len(set(root_hashes)) != len(root_hashes):
            raise LocalMcpConfigError("Local MCP root identities must be unique")
        if transport == "stdio":
            command = Path(str(raw.get("command") or ""))
            if not command.is_absolute():
                raise LocalMcpConfigError(
                    "stdio command must be an absolute fixed path"
                )
            args = raw.get("args", [])
            if (
                not isinstance(args, list)
                or len(args) > 100
                or not all(isinstance(item, str) for item in args)
            ):
                raise LocalMcpConfigError("stdio args must be a bounded string list")
            cwd_value = raw.get("cwd")
            cwd = Path(str(cwd_value)) if cwd_value is not None else None
            if cwd is not None and not cwd.is_absolute():
                raise LocalMcpConfigError("stdio cwd must be an absolute fixed path")
            if raw.get("url") or headers:
                raise LocalMcpConfigError("stdio server cannot configure HTTP fields")
            return cls(
                local_server_id=local_server_id,
                display_name=display_name,
                transport=transport,
                command=str(command),
                args=tuple(args),
                cwd=str(cwd) if cwd else None,
                environment_bindings=env,
                call_timeout_seconds=timeout,
                roots=roots,
            )
        if transport not in {"streamable_http", "private_http"}:
            raise LocalMcpConfigError("Unsupported local MCP transport")
        if raw.get("command") or raw.get("args") or raw.get("cwd") or env:
            raise LocalMcpConfigError("HTTP server cannot configure stdio fields")
        approved = bool(raw.get("approved_private_network", False))
        if transport == "private_http" and not approved:
            raise LocalMcpConfigError(
                "private_http requires approved_private_network=true in local config"
            )
        if transport == "private_http" and roots:
            raise LocalMcpConfigError(
                "private_http servers cannot receive thin-client filesystem roots"
            )
        url = _validated_http_url(raw.get("url"), private=transport == "private_http")
        return cls(
            local_server_id=local_server_id,
            display_name=display_name,
            transport=transport,
            url=url,
            header_bindings=headers,
            approved_private_network=approved,
            call_timeout_seconds=timeout,
            roots=roots,
        )

    def public_descriptor(self) -> dict[str, Any]:
        descriptor: dict[str, Any] = {
            "local_server_id": self.local_server_id,
            "display_name": self.display_name,
            "transport": self.transport,
        }
        if self.roots:
            descriptor["roots"] = [root.public_descriptor() for root in self.roots]
        return descriptor
