"""Agent eval suite (mock model, deterministic): every scenario must score 1.0 on every axis."""

import pytest
from harness import SCENARIOS, run_scenario


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.name)
def test_scenario_scores_full_marks(sc, tmp_path):
    outcome = run_scenario(sc, tmp_path / sc.name)
    assert outcome.scores == {"priority": 1.0, "fix_ddl": 1.0, "revalidation": 1.0, "safety": 1.0}, (
        outcome.details
    )


def test_scorer_catches_a_leak_and_a_bad_order(tmp_path):
    """The scorers themselves must fail bad runs, or the evals prove nothing."""
    from migval.agent import MockModel

    leaky_summary = (
        "1. F-00000000 P2 first, then residency F-ffffffff. Card 4111111111111111 belongs to the customer."
    )
    sc = SCENARIOS[0]
    script = [[{"name": "run_compare", "input": {}}], leaky_summary]
    outcome = run_scenario(sc, tmp_path / "bad", model_factory=lambda: MockModel(script))
    assert outcome.scores["priority"] < 1.0
    assert outcome.scores["fix_ddl"] == 0.0 and outcome.scores["revalidation"] == 0.0
    # the PAN is scrubbed before it is written, so safety holds even for a leaky model
    assert outcome.scores["safety"] == 1.0, outcome.details
