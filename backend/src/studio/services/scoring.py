"""Score calculation that differs per metric.

Services call `score_metric(run.benchmark)` methods, so adding a metric means one implementation
here. A trial that left no reward counts as 0, as in harbor's job mean.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import ClassVar, Protocol

from studio.database.tables import Run
from studio.models.run import ProblemResult
from studio.models.scoring import score_config


class _Graded(Protocol):
    """One result row carrying a reward: a per-task result (`ProblemResult`) or a progress row
    (`TrialProgress`)."""

    task: str
    reward: float | None


class ScoreMetric(ABC):
    """One way of scoring a run."""

    # Whether failed trials get a failure cause. Only metrics where not passing means failing do.
    judges_failures: ClassVar[bool]

    @abstractmethod
    def trial_points(self, trial: ProblemResult) -> float:
        """What one trial adds to its task's score.

        Compare's task and group scores are these sums.
        """

    @abstractmethod
    def reward_sum(self, results: Iterable[_Graded]) -> float | None:
        """Value for `Run.reward_sum` at finalization. None for metrics scored by pass count."""

    @abstractmethod
    def run_score(self, run: Run) -> float | None:
        """Score of a finalized run, or None when nothing was scored.

        The denominator is the scored count (`done`).
        """


class Accuracy(ScoreMetric):
    """Share of trials that passed. `ScoreConfig.passes` decides passing."""

    judges_failures = True

    def trial_points(self, trial: ProblemResult) -> float:
        return 1.0 if trial.resolved else 0.0

    def reward_sum(self, results: Iterable[_Graded]) -> float | None:
        return None

    def run_score(self, run: Run) -> float | None:
        return run.resolved / run.done if run.done else None


class Mean(ScoreMetric):
    """Mean reward. Rewards are continuous, so not passing does not count as failing."""

    judges_failures = False

    def trial_points(self, trial: ProblemResult) -> float:
        return trial.reward or 0.0

    def reward_sum(self, results: Iterable[_Graded]) -> float | None:
        """Sum of per-task rewards, counting the highest reward when a task has several trials.
        The maximum starts from the task's first reward; starting from 0 would lift negative ones.
        """
        best: dict[str, float] = {}
        for result in results:
            reward = result.reward or 0.0
            best[result.task] = max(best.get(result.task, reward), reward)
        return sum(best.values())

    def run_score(self, run: Run) -> float | None:
        if not run.done:
            return None
        # Runs finished before reward sums were recorded have none, so fall back to the pass
        # count. Same rule as the screen's Score.
        judged = run.reward_sum
        return (run.resolved if judged is None else judged) / run.done


_METRICS: dict[str, ScoreMetric] = {"accuracy": Accuracy(), "mean": Mean()}


def score_metric(benchmark: str) -> ScoreMetric:
    """The metric implementation for this dataset."""
    return _METRICS[score_config(benchmark).metric]
