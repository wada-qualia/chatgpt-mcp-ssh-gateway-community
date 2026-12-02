from __future__ import annotations

from pathlib import Path

import yaml
from gateway_api.routers.mcp_chat_usage import router


def test_analytics_contract_covers_all_exposed_routes() -> None:
    contract = (
        Path(__file__).resolve().parents[3]
        / "contracts"
        / "mcp-chat-token-analytics"
        / "v1"
        / "openapi.yaml"
    )
    spec = yaml.safe_load(contract.read_text(encoding="utf-8"))
    assert spec["openapi"] == "3.1.0"
    assert set(spec["paths"]) == {route.path for route in router.routes}
    assert all("get" in resource for resource in spec["paths"].values())
    assert len(spec["paths"]) == 4
