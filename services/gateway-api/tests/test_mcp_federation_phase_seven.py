from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml
from gateway_api.config import Settings
from gateway_api.routers.mcp import _legacy_tools, _tools
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REQUIRED_SCENARIOS = {
    "catalog_only_no_public_schema",
    "exact_revision_dispatch",
    "schema_change_rejection",
    "malicious_metadata",
    "false_read_only_annotations",
    "oauth_audience_isolation",
    "ssrf_dns_rebinding",
    "recursion",
    "quotas",
    "oversized_results",
    "thin_client_reconnect",
    "thin_client_impersonation",
    "stale_approvals",
    "unknown_write_outcomes",
    "projection_rollback",
    "unchanged_legacy_tools",
    "local_mcp_end_to_end",
    "machine_readable_contracts",
    "jenkins_readonly_facade",
    "controlled_pilot_allowlist",
}
REQUIRED_LEVELS = {
    "unit",
    "contract",
    "integration",
    "compatibility",
    "failure_injection",
    "e2e",
}


def _manifest() -> dict:
    root = Path(__file__).resolve().parents[3]
    return yaml.safe_load(
        (root / "configs/mcp-federation/phase-7-acceptance.yaml").read_text()
    )


def test_phase_seven_manifest_and_legacy_surface_are_locked() -> None:
    root = Path(__file__).resolve().parents[3]
    manifest = _manifest()
    assert manifest["task"] == "CMG-FED-700"
    assert set(manifest["required_levels"]) == REQUIRED_LEVELS

    scenarios = {item["id"]: item for item in manifest["scenarios"]}
    assert set(scenarios) == REQUIRED_SCENARIOS
    covered_levels = {
        level for item in scenarios.values() for level in item.get("levels", [])
    }
    assert covered_levels == REQUIRED_LEVELS

    for scenario in scenarios.values():
        assert scenario["levels"]
        assert scenario["nodeids"]
        for nodeid in scenario["nodeids"]:
            relative_path, test_name = nodeid.split("::", 1)
            test_path = root / relative_path
            assert test_path.is_file(), nodeid
            tree = ast.parse(test_path.read_text())
            functions = {
                node.name
                for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            assert test_name in functions, nodeid

    settings = Settings(
        _env_file=None,
        gateway_docker_enabled=False,
        gateway_ssh_command_profile_default="unrestricted",
    )
    legacy = _legacy_tools(settings, "unrestricted")
    digest = hashlib.sha256(
        json.dumps(
            legacy,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    assert len(legacy) == manifest["legacy_tool_count"]
    assert digest == manifest["legacy_surface_sha256"]
    assert _tools(settings, "unrestricted") == legacy
    names = [str(tool["name"]) for tool in legacy]
    assert len(names) == len(set(names))
    assert {"mcp_call", "mcp_invoke", "mcp_execute"}.isdisjoint(names)


def _load_script_module(relative_path: str, module_name: str):
    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(module_name, root / relative_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_local_readonly_pilot_runs_over_real_stdio_mcp() -> None:
    root = Path(__file__).resolve().parents[3]
    script = root / "scripts/pilot/local_readonly_mcp.py"

    async def scenario() -> None:
        parameters = StdioServerParameters(command=sys.executable, args=[str(script)])
        async with stdio_client(parameters) as (read, write):  # noqa: SIM117
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                tools = {tool.name: tool for tool in listed.tools}
                assert set(tools) == {"pilot_ping", "pilot_echo", "pilot_clock"}
                assert all(tool.annotations is not None for tool in tools.values())
                assert all(
                    tool.annotations.read_only_hint is True for tool in tools.values()
                )
                assert all(
                    tool.annotations.destructive_hint is False for tool in tools.values()
                )

                ping = await session.call_tool("pilot_ping", {})
                assert ping.is_error is False
                assert ping.structured_content == {
                    "status": "ok",
                    "fixture": "phase7-local-readonly-v1",
                }
                echo = await session.call_tool(
                    "pilot_echo", {"message": "  phase7    exact schema  "}
                )
                assert echo.is_error is False
                assert echo.structured_content == {
                    "message": "phase7 exact schema",
                    "length": 19,
                }

    asyncio.run(scenario())


def test_jenkins_readonly_facade_is_bounded_and_has_no_mutating_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.skip("Private Jenkins pilot is excluded from community source")
    module = _load_script_module(
        "scripts/pilot/jenkins_readonly_mcp.py", "phase7_jenkins_readonly_mcp"
    )
    monkeypatch.setenv("JENKINS_BASE_URL", "https://jenkins.example.test")
    assert module._base_url() == "https://jenkins.example.test"
    for unsafe in (
        "https://user:secret@jenkins.example.test",
        "https://jenkins.example.test?token=secret",
        "file:///tmp/jenkins",
    ):
        monkeypatch.setenv("JENKINS_BASE_URL", unsafe)
        with pytest.raises(RuntimeError):
            module._base_url()
    monkeypatch.setenv("JENKINS_BASE_URL", "https://jenkins.example.test")
    assert module._job_segments("folder/read-only-job") == ["folder", "read-only-job"]
    for unsafe_job in ("../unsafe", "folder/../unsafe", "job?token=secret"):
        with pytest.raises(ValueError):
            module._job_segments(unsafe_job)

    async def scenario() -> None:
        listed = await module.mcp.list_tools()
        names = {tool.name for tool in listed}
        assert names == {
            "jenkins_server_info",
            "jenkins_list_jobs",
            "jenkins_build_status",
        }
        assert all(tool.annotations is not None for tool in listed)
        assert all(tool.annotations.read_only_hint is True for tool in listed)
        assert all(tool.annotations.destructive_hint is False for tool in listed)
        assert not any(
            word in name
            for name in names
            for word in ("build_trigger", "cancel", "configure", "delete", "console")
        )

    asyncio.run(scenario())
