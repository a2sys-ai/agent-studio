"""The progress plugin writes to `file://` prefixes in the layout the server reads.

Runs the plugin with its default uploader against temporary directories: progress.json and a
finished trial's folder under `<results>/jobs/<run_id>/`, spans flat under `<spans>/`.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harbor.trial.hooks import TrialEvent  # noqa: E402
from trace_id import session_id  # noqa: E402

from plugins.progress import ProgressPlugin  # noqa: E402

RUN = "run-x"


class _Job:
    def __init__(self, job_dir: Path) -> None:
        self.job_dir = job_dir
        self.config = SimpleNamespace(
            n_concurrent_trials=1,
            retry=SimpleNamespace(max_retries=0, include_exceptions=None, exclude_exceptions=None),
        )

    def __len__(self) -> int:
        return 2

    def add_hook(self, event, callback) -> None:
        pass


def _event(kind: TrialEvent, trial: str) -> SimpleNamespace:
    result = SimpleNamespace(
        exception_info=None, verifier_result=SimpleNamespace(rewards={"reward": 1.0})
    )
    return SimpleNamespace(event=kind, trial_name=trial, task_name=f"task-{trial}", result=result)


class LocalProgressTest(unittest.IsolatedAsyncioTestCase):
    async def test_progress_trials_and_spans_land_where_the_server_reads(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / "results" / RUN
            span_dir = root / "spans"
            job_dir = root / "workspace" / "jobs" / RUN
            job_dir.mkdir(parents=True)
            env = {
                "GCS_RESULT_PREFIX": f"file://{results}",
                "GCS_SPAN_PREFIX": f"file://{span_dir}",
            }
            with patch.dict(os.environ, env):
                plugin = ProgressPlugin(interval_sec=3600, span_interval_sec=3600)
                await plugin.on_job_start(_Job(job_dir))
                # trial-b's span name is already taken; the plugin must leave that file alone.
                span_dir.mkdir()
                taken = span_dir / f"{session_id(RUN, 'trial-b')}-span-b.jsonl"
                taken.write_text("written earlier\n")
                try:
                    for trial in ("trial-a", "trial-b"):
                        await plugin._record(_event(TrialEvent.START, trial))
                        trial_dir = job_dir / trial
                        (trial_dir / "agent").mkdir(parents=True)
                        (trial_dir / "result.json").write_text(f'{{"trial": "{trial}"}}')
                        span = {"trace_id": session_id(RUN, trial), "span_id": f"span-{trial[-1]}"}
                        (trial_dir / "agent" / "spans.jsonl").write_text(json.dumps(span) + "\n")
                        await plugin._record(_event(TrialEvent.END, trial))
                finally:
                    await plugin.on_job_end(None)

            written = results / "jobs" / RUN
            progress = json.loads((written / "progress.json").read_text())
            self.assertEqual(
                {(t["trial"], t["phase"]) for t in progress["trials"]},
                {("trial-a", "done"), ("trial-b", "done")},
            )
            for trial in ("trial-a", "trial-b"):
                self.assertEqual(
                    json.loads((written / trial / "result.json").read_text()), {"trial": trial}
                )
                self.assertTrue((written / trial / "agent" / "spans.jsonl").is_file())
            fresh = span_dir / f"{session_id(RUN, 'trial-a')}-span-a.jsonl"
            self.assertEqual(json.loads(fresh.read_text())["span_id"], "span-a")
            self.assertEqual(taken.read_text(), "written earlier\n")
            self.assertEqual(
                sorted(p.name for p in span_dir.iterdir()), sorted([fresh.name, taken.name])
            )
            self.assertEqual(sorted(p.name for p in results.iterdir()), ["jobs"])


if __name__ == "__main__":
    unittest.main()
