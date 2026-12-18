from typing import get_args

import pytest

from studio.models.scoring import SCORE_CONFIGS, SCORING_METHODS, ScoreConfig, score_config
from studio.services import scoring


def test_every_metric_name_has_an_implementation():
    """Every metric name has an implementation.

    Adding only a name to `ScoreConfig.metric` would stop that dataset's finalization with KeyError.
    """
    names = set(get_args(ScoreConfig.model_fields["metric"].annotation))

    assert names == set(scoring._METRICS)
    assert {config.metric for config in SCORE_CONFIGS.values()} <= names


def test_a_dataset_outside_the_table_is_scored_by_accuracy():
    config = score_config("terminal-bench")

    assert config.metric == "accuracy"
    assert config.passes(1.0) and not config.passes(0.99)
    assert isinstance(scoring.score_metric("terminal-bench"), scoring.Accuracy)


def test_a_mean_dataset_with_a_pass_has_full_marks_at_one():
    """`Run.judged_reward_sum` subtracts 1 from the sum per fail verdict. Verdicts apply only to
    passed trials, so the pass threshold and the upper bound must be 1 for such a trial to add
    exactly 1. Adding a mean dataset with another range needs that calculation changed first."""
    for name, config in SCORE_CONFIGS.items():
        if config.metric == "mean" and config.pass_threshold is not None:
            assert config.pass_threshold == config.reward_max == 1, name


@pytest.mark.parametrize(
    "benchmark",
    [
        "automationbench",
        "openthoughts-tblite",
        "lawbench",
        "pixiu",
        "qcircuitbench",
        "reasoning-gym-easy",
        "reasoning-gym-hard",
        "strongreject",
    ],
)
def test_a_dataset_whose_verifier_gives_partial_credit_is_scored_by_mean(benchmark):
    """Datasets whose grader gives partial scores between 0 and 1; accuracy would fail 0.74."""
    config = score_config(benchmark)

    shape = (config.metric, config.reward_min, config.reward_max, config.unit)

    assert shape == ("mean", 0, 1, "pt")
    assert benchmark in SCORING_METHODS


def test_algotune_counts_a_solver_that_never_loaded_as_zero():
    """The grader writes 0 and overwrites it only after timing the solver; a lower bound of 1
    would put that 0 out of range."""
    assert score_config("algotune").reward_min == 0
    assert "0 if the solver fails to load" in SCORING_METHODS["algotune"]


@pytest.mark.parametrize(
    ("unit", "value", "text"),
    [("pct", 0.5, "50.0%"), ("pt", 0.714, "71.4"), ("x", 0.5, "0.50×"), ("raw", -0.25, "-0.25")],
)
def test_format_writes_a_value_like_the_screen(unit, value, text):
    """Same text as `formatScore` in `frontend/src/routes/runs/scoring.ts`."""
    config = ScoreConfig(
        metric="mean", reward_min=0, reward_max=1, pass_threshold=1, bar_max=1, unit=unit
    )

    assert config.format(value) == text
