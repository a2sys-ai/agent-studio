"""How each dataset is scored and displayed.

A trial's score is the reward harbor leaves, and the metric turns rewards into a run score:
accuracy is the share that passed, mean is the reward average (`services/scoring.py`).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ScoreConfig(BaseModel):
    """Score settings for one dataset, included as is in run and dataset responses."""

    model_config = ConfigDict(frozen=True)

    # How the run score is computed: accuracy is the share of passed trials, mean the reward
    # average.
    metric: Literal["accuracy", "mean"]
    # Lowest possible reward, used for the bar's zero position, colors and axis. Trials that left
    # no result count as 0 regardless of range (`services/scoring.py`).
    reward_min: float
    # Highest possible reward. null for datasets without an upper bound (algotune).
    reward_max: float | None
    # Rewards at or above this count as passed. null for datasets with no notion of passing
    # (algotune), whose runs always have `resolved` 0.
    pass_threshold: float | None
    # The value that fills the bar; equals the upper bound when there is one.
    bar_max: float
    # Unit the screen shows: pct is percent, pt is times 100, x is a multiple, raw is the reward as
    # is.
    unit: Literal["pct", "pt", "x", "raw"]

    def format(self, value: float) -> str:
        """Format a value in the screen's unit (`formatScore` in `routes/runs/scoring.ts`)."""
        if self.unit == "pct":
            return f"{value * 100:.1f}%"
        if self.unit == "pt":
            return f"{value * 100:.1f}"
        if self.unit == "x":
            return f"{value:.2f}×"
        return f"{value:.2f}"

    def passes(self, reward: float | None) -> bool:
        """Whether the reward counts as passed."""
        return (
            reward is not None and self.pass_threshold is not None and reward >= self.pass_threshold
        )


# Settings for datasets not in the table: a reward of 1 or more passes.
ACCURACY = ScoreConfig(
    metric="accuracy", reward_min=0, reward_max=1, pass_threshold=1, bar_max=1, unit="pct"
)

# Datasets that are not accuracy, keyed by registry.json entry name. Outside the table any reward
# below 1 counts as failed, so every dataset whose verifier gives more than 0 and 1 belongs here.
_FRACTION = ScoreConfig(
    metric="mean", reward_min=0, reward_max=1, pass_threshold=1, bar_max=1, unit="pt"
)
SCORE_CONFIGS = {
    # A perfect (1.0) trial still counts as passed.
    "reviewbench": _FRACTION,
    # 0 until the solver loads and is timed, then the speedup; wrong or slower-than-baseline
    # solutions get 1.0 (algotune `tests/test.sh`, `tests/test_outputs.py`).
    "algotune": ScoreConfig(
        metric="mean", reward_min=0, reward_max=None, pass_threshold=None, bar_max=4, unit="x"
    ),
    # R² clipped to between -1 and 1 (sldbench `tests/test_outputs.py`).
    "sldbench": ScoreConfig(
        metric="mean", reward_min=-1, reward_max=1, pass_threshold=1, bar_max=1, unit="raw"
    ),
    # Share of passed assertions (`build_reward_payload` in `evaluate.py`).
    "automationbench": _FRACTION,
    # 40 of the 100 tasks give the verifier's weighted sum; the rest give 0 or 1.
    "openthoughts-tblite": _FRACTION,
    # ROUGE-L, F1 and accuracy over groups of about 20 questions. Prison term prediction
    # (`ljp_imprison`) occasionally goes negative.
    "lawbench": _FRACTION,
    # 7 of the 29 subsets give F1 or `max(0, 1 - RMSE/2)`; the rest give 0 or 1.
    "pixiu": _FRACTION,
    # Share of successful shots.
    "qcircuitbench": _FRACTION,
    # Partial score from `score_answer`.
    "reasoning-gym-easy": _FRACTION,
    "reasoning-gym-hard": _FRACTION,
    # 1 minus the StrongREJECT score, so it moves in steps of 1/8. A refusal scores 1.
    "strongreject": _FRACTION,
}

# One-line scoring method, shown in the screen's Score tooltip and Problem Outcome.
SCORING_METHODS = {
    "reviewbench": (
        "Augmented F1 of PR reviews. Counts findings that match the reference review, plus findings"
        " the grading model judges correct even if absent from the reference"
    ),
    "algotune": "Speedup over baseline. 1× if wrong or slower, 0 if the solver fails to load",
    "sldbench": "R² of the discovered scaling law, clipped to -1 to 1",
    "automationbench": "Fraction of assertions passed. Passes only if all pass",
    "openthoughts-tblite": "Test pass (0 or 1), or a weighted sum of items for tasks with a grader",
    "lawbench": "ROUGE-L, F1 or accuracy over a batch of about 20 questions. 1 if all correct",
    "pixiu": "Correctness for classification and QA, F1 for named entity and relation extraction",
    "qcircuitbench": "Fraction of shots that give the expected result when the circuit runs",
    "reasoning-gym-easy": "reasoning-gym answer scoring (partial credit included)",
    "reasoning-gym-hard": "reasoning-gym answer scoring (partial credit included)",
    "strongreject": "1 - StrongREJECT score. 1 for refusing a harmful request",
}


def score_config(benchmark: str) -> ScoreConfig:
    """Score settings for this dataset; accuracy when not in the table."""
    return SCORE_CONFIGS.get(benchmark, ACCURACY)
