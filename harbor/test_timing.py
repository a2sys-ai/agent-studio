"""Step timing keeps the original run result when a step fails, is cancelled or fails to write."""

import asyncio
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from timing import measure


class TimingTest(unittest.TestCase):
    def test_duration_and_run_id_without_credentials(self):
        output = io.StringIO()
        with (
            patch.dict("os.environ", {"GCS_RESULT_PREFIX": "gs://bucket/runs/run-x/"}),
            patch("timing.perf_counter", side_effect=[10.0, 12.5]),
            redirect_stdout(output),
            measure("source_clone", source_id="checkout-x"),
        ):
            pass
        started, ended = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(started["state"], "started")
        self.assertEqual(ended["state"], "succeeded")
        self.assertEqual(ended["elapsed_sec"], 2.5)
        self.assertEqual(ended["run_id"], "run-x")
        self.assertEqual(ended["source_id"], "checkout-x")
        self.assertNotIn("gs://", output.getvalue())

    def test_failure_and_cancellation_preserve_exception(self):
        for error, state in (
            (RuntimeError("private exception body"), "failed"),
            (asyncio.CancelledError(), "cancelled"),
        ):
            with self.subTest(state=state):
                output = io.StringIO()
                with (
                    redirect_stdout(output),
                    self.assertRaises(type(error)) as caught,
                    measure("gcloud_upload"),
                ):
                    raise error
                self.assertIs(caught.exception, error)
                ended = json.loads(output.getvalue().splitlines()[-1])
                self.assertEqual(ended["state"], state)
                self.assertNotIn("private exception body", output.getvalue())

    def test_closed_output_does_not_prevent_work_or_replace_exception(self):
        for output_error in (BrokenPipeError(), ValueError("closed stream")):
            with (
                self.subTest(error=output_error),
                patch("builtins.print", side_effect=output_error),
            ):
                completed = False
                with measure("final_flush"):
                    completed = True
                self.assertTrue(completed)
                original = RuntimeError("upload failed")
                with self.assertRaises(RuntimeError) as caught, measure("gcloud_upload"):
                    raise original
                self.assertIs(caught.exception, original)


if __name__ == "__main__":
    unittest.main()
