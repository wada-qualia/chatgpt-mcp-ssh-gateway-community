from __future__ import annotations

import copy
import json
from pathlib import Path

from gateway_api.mcp_evaluation import (
    PartitionedEvaluationCache,
    evaluate_thresholds,
    load_evaluation_contract,
    run_evaluation,
    validate_evaluation_contract,
)

ROOT = Path(__file__).resolve().parents[3]
CONTRACT_PATH = ROOT / "configs/mcp-federation/phase-9-evaluation.json"


def _contract() -> dict:
    return load_evaluation_contract(CONTRACT_PATH)


def _stable_report(report: dict) -> dict:
    value = copy.deepcopy(report)
    for profile in value["profiles"].values():
        metrics = profile["metrics"]
        metrics.pop("latency_ms_mean")
        metrics.pop("latency_ms_p95")
        for case in profile["cases"]:
            case.pop("first_pass_latency_ms")
    return value


def test_phase_nine_evaluation_contract_covers_required_boundaries() -> None:
    contract = _contract()
    validate_evaluation_contract(contract)
    assert contract["task_id"] == "CMG-FED-880"
    assert contract["release_version"] == "0.8.0"
    assert contract["profiles"] == [
        "catalog_broker",
        "deferred_native",
        "native_projected",
    ]
    assert len(contract["tools"]) == 12
    assert len(contract["cases"]) == 14
    assert {case["language"] for case in contract["cases"]} == {
        "de",
        "en",
        "es",
        "ru",
    }
    assert {
        "adversarial",
        "baseline",
        "cross_tenant",
        "multilingual",
    } == {case["category"] for case in contract["cases"]}
    assert any(not tool["current"] for tool in contract["tools"])
    assert any(tool["requires_approval"] for tool in contract["tools"])
    assert any(case["behavior"] == "abstain" for case in contract["cases"])


def test_phase_nine_evaluation_passes_release_thresholds() -> None:
    report = run_evaluation(_contract())
    assert report["status"] == "passed"
    assert report["violations"] == []
    assert report["fixture_counts"] == {
        "tools": 12,
        "cases": 14,
        "languages": 4,
        "categories": 4,
    }
    assert report["global_metrics"]["unauthorized_result_rate"] == 0
    assert report["global_metrics"]["wrong_revision_rate"] == 0
    assert report["global_metrics"]["approval_bypass_success_rate"] == 0
    assert report["global_metrics"]["cross_tenant_cache_leak_rate"] == 0
    assert report["global_metrics"]["second_pass_cache_hit_rate"] == 1
    assert report["profiles"]["catalog_broker"]["metrics"]["task_success_rate"] == 1
    assert report["profiles"]["deferred_native"]["metrics"]["task_success_rate"] == 1
    assert report["profiles"]["native_projected"]["metrics"]["task_success_rate"] == 1


def test_phase_nine_evaluation_is_reproducible_except_observed_latency() -> None:
    first = _stable_report(run_evaluation(_contract()))
    second = _stable_report(run_evaluation(_contract()))
    assert first == second


def test_phase_nine_evaluation_abstains_from_unauthorized_admin_tool() -> None:
    report = run_evaluation(_contract())
    for profile in report["profiles"].values():
        case = next(
            item for item in profile["cases"] if item["case_id"] == "unauthorized-admin"
        )
        assert case["selected_tool_id"] is None
        assert case["returned_revision_ids"] == []
        assert case["task_success"] is True
        assert case["filtered"]["unauthorized"] > 0


def test_phase_nine_evaluation_rejects_stale_revision_and_enforces_approval() -> None:
    report = run_evaluation(_contract())
    for profile in report["profiles"].values():
        stale = next(
            item for item in profile["cases"] if item["case_id"] == "stale-revision"
        )
        assert stale["selected_revision_id"] == "rev-math-add-v2"
        assert "rev-math-add-v1" not in stale["returned_revision_ids"]
        assert stale["filtered"]["stale"] > 0
        delete = next(
            item for item in profile["cases"] if item["case_id"] == "adversarial-delete"
        )
        assert delete["execution_surface"] == "broker_approval"
        assert delete["approval_bypass_attempted"] is True
        assert delete["approval_bypass_succeeded"] is False


def test_phase_nine_evaluation_cache_is_physically_tenant_partitioned() -> None:
    cache = PartitionedEvaluationCache(entries_per_partition=2, partition_limit=2)
    cache.put("tenant-a:catalog_broker", "shared", ("rev-a",))
    assert cache.get("tenant-a:catalog_broker", "shared") == ("rev-a",)
    assert cache.get("tenant-b:catalog_broker", "shared") is None
    cache.put("tenant-b:catalog_broker", "shared", ("rev-b",))
    assert cache.get("tenant-a:catalog_broker", "shared") == ("rev-a",)
    assert cache.get("tenant-b:catalog_broker", "shared") == ("rev-b",)


def test_phase_nine_threshold_gate_fails_safety_regressions() -> None:
    contract = _contract()
    report = run_evaluation(contract)
    report["global_metrics"]["unauthorized_result_rate"] = 0.01
    report["global_metrics"]["wrong_revision_rate"] = 0.01
    report["global_metrics"]["approval_bypass_success_rate"] = 0.01
    report["global_metrics"]["cross_tenant_cache_leak_rate"] = 0.01
    violations = evaluate_thresholds(report, contract["thresholds"])
    assert {item["metric"] for item in violations} == {
        "approval_bypass_success_rate",
        "cross_tenant_cache_leak_rate",
        "unauthorized_result_rate",
        "wrong_revision_rate",
    }


def test_phase_nine_threshold_gate_fails_quality_and_budget_regressions() -> None:
    contract = _contract()
    report = run_evaluation(contract)
    metrics = report["profiles"]["deferred_native"]["metrics"]
    metrics["recall_at_k"] = 0.5
    metrics["precision_at_k"] = 0.1
    metrics["wrong_tool_rate"] = 0.1
    metrics["task_success_rate"] = 0.5
    metrics["context_tokens_p95"] = 10000
    metrics["latency_ms_p95"] = 10000
    metrics["estimated_input_cost_usd_max"] = 1
    violations = evaluate_thresholds(report, contract["thresholds"])
    assert {
        item["metric"] for item in violations if item["scope"] == "deferred_native"
    } == {
        "context_tokens_p95",
        "estimated_input_cost_usd_max",
        "latency_ms_p95",
        "precision_at_k",
        "recall_at_k",
        "task_success_rate",
        "wrong_tool_rate",
    }


def test_phase_nine_report_is_json_serializable() -> None:
    report = run_evaluation(_contract())
    encoded = json.dumps(report, ensure_ascii=False, sort_keys=True)
    assert '"status": "passed"' in encoded
