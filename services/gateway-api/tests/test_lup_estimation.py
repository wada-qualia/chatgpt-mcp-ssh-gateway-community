from __future__ import annotations

from datetime import UTC, datetime
import json
from uuid import UUID
from pathlib import Path

from gateway_api.usage_estimation import (
    CalibrationSample,
    FinalResponseCountMetrics,
    estimate_visible_final_response,
    evaluate_calibration,
)
from gateway_api.usage_final_lifecycle import SdkFinalLifecyclePublisher


def _model() -> dict[str, object]:
    return {
        "provider": "openai",
        "requested_model": "gpt-5.6-thinking",
        "resolved_model": "gpt-5.6-thinking-2026-07-01",
    }


def test_final_response_estimate_is_bounded_versioned_and_content_free() -> None:
    usage = estimate_visible_final_response(
        model=_model(),
        metrics=FinalResponseCountMetrics(
            visible_character_count=420,
            visible_utf8_byte_count=420,
            visible_word_count=78,
        ),
    )
    assert usage["measurement_kind"] == "heuristic_estimate"
    assert usage["covered_categories"] == ["output"]
    assert usage["tokens"] == {"output_tokens": 105}
    evidence = usage["estimation"]
    assert evidence["estimator_profile_id"] == "gateway-visible-final-response-v1"
    assert evidence["estimator_version"] == "1.0.0"
    assert evidence["lower_bound_tokens"] <= 105 <= evidence["upper_bound_tokens"]
    assert evidence["covered_inputs"] == ["final_response"]
    assert evidence["excluded_inputs"] == [
        "system_context",
        "hidden_reasoning",
        "provider_transformations",
        "cached_context",
        "unknown_internal_calls",
    ]
    serialized = json.dumps(usage, sort_keys=True)
    assert "response text" not in serialized
    assert "hidden reasoning" not in serialized


def test_numeric_reference_calibration_covers_exact_samples() -> None:
    root = Path(__file__).resolve().parents[3]
    payload = json.loads(
        (root / "configs/lup/final-response-calibration-v1.json").read_text(
            encoding="utf-8"
        )
    )
    report = evaluate_calibration(CalibrationSample(**item) for item in payload)
    assert report.sample_count == len(payload)
    assert report.bound_coverage >= 0.95
    assert report.mean_absolute_percentage_error < 0.25
    assert report.maximum_absolute_percentage_error < 0.40


def test_sdk_measurement_preserves_estimation_evidence() -> None:
    import pytest

    pytest.importorskip("klab_llm_usage", reason="Private LUP SDK not distributed with community source")
    usage = estimate_visible_final_response(
        model=_model(),
        metrics=FinalResponseCountMetrics(
            visible_character_count=420,
            visible_utf8_byte_count=420,
            visible_word_count=78,
        ),
    )
    measurement = SdkFinalLifecyclePublisher._usage_measurement(
        usage=usage,
        request_id="estimate-request-1",
        occurred_at=datetime(2026, 7, 24, 11, 0, tzinfo=UTC),
        event_id=UUID("00000000-0000-0000-0000-000000000101"),
        observation_id=UUID("00000000-0000-0000-0000-000000000102"),
        causation_id=UUID("00000000-0000-0000-0000-000000000103"),
    )
    assert measurement.measurement_kind.value == "heuristic_estimate"
    assert measurement.tokens.output_tokens == 105
    assert measurement.estimation is not None
    assert measurement.estimation.estimator_profile_id == (
        "gateway-visible-final-response-v1"
    )
    assert measurement.estimation.estimator_version == "1.0.0"
    assert tuple(value.value for value in measurement.estimation.covered_inputs) == (
        "final_response",
    )
    assert tuple(value.value for value in measurement.estimation.excluded_inputs) == (
        "system_context",
        "hidden_reasoning",
        "provider_transformations",
        "cached_context",
        "unknown_internal_calls",
    )
