"""What the API tests start from: one Experiment with its Agents, a provider key and a Task set."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.config import DEMO_USER_EMAIL
from studio.database.base import naive_utcnow
from studio.database.tables import (
    Agent,
    ApiKey,
    DatasetPublication,
    Experiment,
    ExperimentAgent,
    Run,
    RunStatus,
    RunVariant,
    TaskSet,
)
from studio.services.api_keys import encrypt_api_key

# The experiment form picks Provider from registered keys, so one provider is added to keep the
# select from starting empty. Submission is refused before the value is used.
DEMO_API_KEY_PROVIDER = "openrouter"
DEMO_API_KEY = "sk-or-v1-demo0000"

# Every Agent links to this one experiment, and every run belongs to it.
DEMO_EXPERIMENT = {
    "name": "agent-prototype comparison",
    "description": "Compares variants of the agent prototype and baselines on the same taskset.",
    "owner": DEMO_USER_EMAIL,
}

# Ten terminal-bench 2.0 tasks on the registry channel. Seeded locked, since the experiment form
# submits only locked sets by reference.
DEMO_TASK_SET = {
    "name": "terminal-bench-easy-10",
    "description": "Easy set: 10 fixed tasks picked from terminal-bench.",
    "dataset": "terminal-bench",
    "dataset_version": "2.0",
    "task_names": [
        "fix-git",
        "fix-ocaml-gc",
        "git-leak-recovery",
        "git-multibranch",
        "hf-model-inference",
        "large-scale-text-editing",
        "llm-inference-batching-scheduler",
        "log-summary-date-ranges",
        "mailman",
        "merge-diff-arc-agi-task",
    ],
}

HARNESS_REPO = "example-org/agent-harness"


async def seed(session: AsyncSession) -> None:
    """Fill the volatile DB with dummy data.

    When pointed at a persistent sqlite file it runs on every boot, so existing data is left alone.
    """
    if await session.scalar(select(Agent).limit(1)):
        return

    experiment = Experiment(**DEMO_EXPERIMENT)
    session.add(experiment)

    # One Agent per branch, with names that differ per branch so the list tells them apart.
    for name, branch, description, labels in (
        (
            "agent-prototype",
            "main",
            "Baseline of the agent prototype. Other variants are compared against this score.",
            ["baseline", "swe"],
        ),
        (
            "verify-loop",
            "feat/loop-until-verified",
            "Takes more turns until it verifies its own answer before replying.",
            ["exp"],
        ),
        (
            "text-tools-gate",
            "feat/text-tools-completion-gate",
            "Adds a completion gate to text tool calls to prevent early exit.",
            ["exp"],
        ),
        (
            "toolcall-repair",
            "fix/repair-invalid-toolcall-args",
            "Repairs broken tool call arguments and calls again.",
            ["fix"],
        ),
    ):
        session.add(
            Agent(
                name=name,
                runtime="deepseek-harness",
                repo="example-org/agent-prototype",
                branch=branch,
                # The root is a Cargo workspace; the installable Python package sits below it.
                package_dir="agent-sdk/sdk/python",
                description=description,
                labels=labels,
                creator="User",
            )
        )
    # An agent whose repo root is the installable package, so no package_dir is needed.
    session.add(
        Agent(
            name="coding-agent",
            runtime="deepseek-harness",
            repo="example-org/coding-agent",
            branch="main",
            description="ACP coding agent built with the agent SDK. The repo root is the package.",
            labels=["acp"],
            creator="User",
        )
    )
    # A public repo, so its version history shows even without a GITHUB_TOKEN.
    session.add(
        Agent(
            name="mini-swe-agent",
            runtime="deepseek-harness",
            repo="SWE-agent/mini-swe-agent",
            branch="main",
            description=(
                "Lightweight open source harness baseline. "
                "Its version history shows even in a preview without a token."
            ),
            labels=["public"],
            creator="User",
        )
    )
    # Two branches that have a run each.
    for name, branch, description in (
        (
            "harness-default",
            "feature/#5-default-easy-evaluation",
            "Default agent SDK run. Has history comparing the same commit across three models.",
        ),
        (
            "harness-core-tools",
            "feat/core-tools",
            "Harness with core tools enabled. For the benchmark automation loop.",
        ),
    ):
        session.add(
            Agent(
                name=name,
                runtime="deepseek-harness",
                repo=HARNESS_REPO,
                branch=branch,
                entry_file="main.py",
                description=description,
                labels=["harness"],
                creator="User",
            )
        )

    session.add(
        ApiKey(
            user_email=DEMO_USER_EMAIL,
            provider=DEMO_API_KEY_PROVIDER,
            key_ciphertext=encrypt_api_key(DEMO_API_KEY),
            key_hint=DEMO_API_KEY[-4:],
        )
    )
    session.add(TaskSet(locked=True, creator="User", **DEMO_TASK_SET))
    # The links need the ids, so flush first.
    await session.flush()
    for agent in await session.scalars(select(Agent)):
        session.add(ExperimentAgent(experiment_id=experiment.id, agent_id=agent.id))
        if agent.repo != HARNESS_REPO:
            continue
        # One finished run per harness Agent. Tests that pick an Agent without runs skip these, and
        # the dataset gets a Best to show.
        session.add(
            Run(
                run_id=f"run-demo-{agent.name}",
                variant=RunVariant(experiment=experiment),
                agent_id=agent.id,
                agent=HARNESS_REPO.split("/")[-1],
                agent_ref=agent.branch,
                model="openrouter/openai/gpt-oss-120b",
                benchmark=DEMO_TASK_SET["dataset"],
                subset=DEMO_TASK_SET["dataset_version"],
                status=RunStatus.COMPLETED,
                resolved=6,
                done=10,
                cost_usd=0.02,
                # Long-finished history needs no inbox entry.
                notified_at=naive_utcnow(),
            )
        )
    # Publish the version in use, as a deployed DB would, so it shows on the Datasets screen.
    session.add(
        DatasetPublication(name=DEMO_TASK_SET["dataset"], version=DEMO_TASK_SET["dataset_version"])
    )
