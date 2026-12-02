from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ValidationError

from gateway_api import dto, mcp_federation_dto
from gateway_api.dto_base import OrmModel


def test_mcp_dto_compatibility_exports_all_35_original_models() -> None:
    names = [
        name
        for name, value in vars(mcp_federation_dto).items()
        if name.startswith("Mcp")
        and isinstance(value, type)
        and issubclass(value, BaseModel)
        and value.__module__ == mcp_federation_dto.__name__
    ]
    assert len(names) == 35
    for name in names:
        assert getattr(dto, name) is getattr(mcp_federation_dto, name)
    assert dto.OrmModel is OrmModel


def test_mcp_dto_wire_schemas_are_identical_from_both_import_paths() -> None:
    names = (
        "McpServerCreate",
        "McpCredentialBindingCreate",
        "McpToolRevisionOut",
        "McpCallReadInput",
        "McpActionPrepareInput",
        "McpActionExecuteInput",
        "McpInvocationOut",
    )
    for name in names:
        legacy = getattr(dto, name)
        bounded = getattr(mcp_federation_dto, name)
        assert json.dumps(legacy.model_json_schema(), sort_keys=True) == json.dumps(
            bounded.model_json_schema(), sort_keys=True
        )
        assert legacy.model_fields.keys() == bounded.model_fields.keys()


def test_orm_projection_keeps_from_attributes_behavior() -> None:
    source = SimpleNamespace(
        subject="subject-1",
        username="operator",
        email=None,
        roles=["admin"],
        provider="keycloak",
    )
    result = dto.UserOut.model_validate(source)
    assert result.subject == source.subject
    assert result.roles == ["admin"]


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "display_name": "Remote",
                "origin": "gateway",
                "transport": "stdio",
                "endpoint_url": "https://example.test/mcp",
            },
            "HTTP transport",
        ),
        (
            {
                "display_name": "Remote",
                "origin": "gateway",
                "transport": "streamable_http",
            },
            "endpoint_url",
        ),
        (
            {
                "display_name": "Remote",
                "origin": "thin_client",
                "transport": "stdio",
            },
            "thin_client_id",
        ),
    ],
)
def test_server_origin_transport_guards_remain_fail_closed(
    payload: dict[str, str], expected: str
) -> None:
    with pytest.raises(ValidationError) as raised:
        mcp_federation_dto.McpServerCreate.model_validate(payload)
    assert expected in str(raised.value)


def test_tool_arguments_reject_caller_controlled_authority() -> None:
    with pytest.raises(ValidationError) as raised:
        dto.McpCallReadInput.model_validate(
            {
                "tool_ref": "server/tool",
                "schema_hash": "a" * 64,
                "arguments": {
                    "owner_subject": "forged-owner",
                    "input": "safe",
                },
            }
        )
    assert "Caller-controlled identity or trust fields are forbidden" in str(
        raised.value
    )


def test_mcp_extra_fields_remain_forbidden() -> None:
    with pytest.raises(ValidationError) as raised:
        dto.McpCredentialBindingCreate.model_validate(
            {
                "binding_type": "service_account",
                "unrecognized_auth_policy": "allow-all",
            }
        )
    assert "extra_forbidden" in str(raised.value)


def test_federated_dto_validation_preserves_strict_action_identity() -> None:
    valid = mcp_federation_dto.McpActionPrepareInput.model_validate(
        {
            "tool_ref": "server/tool",
            "schema_hash": "c" * 64,
            "arguments": {"input": "data"},
            "justification": "Approved read-only inspection",
            "idempotency_key": "execution-1",
        }
    )
    assert valid.idempotency_key == "execution-1"
    assert valid.arguments == {"input": "data"}
