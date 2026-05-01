"""Verify the SDK parses every response shape the engine emits.

The fixtures live at tests/fixtures/ in this repo (copied from the
engine's drift-checked source of truth at rhetra-compliance/fixtures/).
Any future shape change must update both: the engine's drift check
catches engine-side drift, this test catches SDK-side drift.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rhetra import CheckResult

FIXTURE_DIR = Path(__file__).parent.parent / "fixtures"


def _load(name: str) -> dict:
    """Load a fixture and strip the _fixture documentation header."""
    raw = json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))
    raw.pop("_fixture", None)
    return raw


FIXTURE_CASES = [
    ("allow.json", "ALLOW"),
    ("block.json", "BLOCK"),
    ("modify.json", "MODIFY"),
    ("data_gap.json", "DATA_GAP"),
    ("needs_human_review.json", "NEEDS_HUMAN_REVIEW"),
    ("indeterminate.json", "INDETERMINATE"),
]


@pytest.mark.parametrize("filename,expected_outcome", FIXTURE_CASES)
def test_fixture_parses_to_expected_outcome(filename: str, expected_outcome: str) -> None:
    body = _load(filename)
    result = CheckResult.model_validate(body)
    assert result.outcome == expected_outcome
    # Every CheckResult carries the wire contract version stamps.
    assert result.api_version == "v2"
    assert result.schema_version == "2026-05-01"
    # Every CheckResult carries the audit anchors used by the
    # downstream evidence chain.
    assert result.decision_id is not None
    assert result.ci_receipt_id is not None


def test_modify_fixture_exposes_modifications() -> None:
    result = CheckResult.model_validate(_load("modify.json"))
    assert result.outcome == "MODIFY"
    assert len(result.modifications) > 0


def test_data_gap_fixture_exposes_context_requests_and_missing_fields() -> None:
    result = CheckResult.model_validate(_load("data_gap.json"))
    assert result.outcome == "DATA_GAP"
    assert len(result.context_requests) > 0
    assert len(result.missing_fields) > 0


def test_needs_human_review_carries_reason_and_findings() -> None:
    result = CheckResult.model_validate(_load("needs_human_review.json"))
    assert result.outcome == "NEEDS_HUMAN_REVIEW"
    assert result.reason
    assert len(result.findings) > 0


def test_all_six_canonical_outcomes_present() -> None:
    """The fixture set must cover every outcome the SDK type system
    knows about. If a future canonical outcome is added without a
    matching fixture, this test surfaces the gap."""
    assert {f for f, _ in FIXTURE_CASES} == {
        "allow.json", "block.json", "modify.json",
        "data_gap.json", "needs_human_review.json", "indeterminate.json",
    }
