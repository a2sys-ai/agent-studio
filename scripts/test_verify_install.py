"""Checks the verdicts of scripts/verify-install.py against an in-memory stand-in for the API.

Run: python3 -m unittest scripts/test_verify_install.py
"""

import contextlib
import importlib.util
import io
import os
import pathlib
import unittest
import urllib.parse
from typing import Any
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "verify_install", pathlib.Path(__file__).with_name("verify-install.py")
)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)

ADMIN = "admin@example.com"
ACCOUNT = "verify-install@example.com"
# The API's own list, kept apart from the script's so a mistake there does not pass here.
FINISHED = {"completed", "failed", "stopped"}
SETTINGS = {
    "STUDIO_URL": "http://studio.test",
    "STUDIO_ADMIN_EMAIL": ADMIN,
    "STUDIO_ADMIN_PASSWORD": "admin-password-secret",
    # Short, so a Run that never ends fails the test instead of hanging it.
    "VERIFY_RUN_TIMEOUT": "1",
}


class FakeStudio:
    """The routes the script calls, with just enough state to follow one run."""

    def __init__(self) -> None:
        self.passwords = {ADMIN: SETTINGS["STUDIO_ADMIN_PASSWORD"]}
        self.users = {ADMIN: {"email": ADMIN, "name": "admin", "role": "admin"}}
        self.signed_in: dict[int, str] = {}
        self.experiments: dict[str, dict[str, Any]] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.keys: list[str] = []
        self.calls: list[tuple[str, str]] = []
        self.observed = 1
        self.swap_compare_runs = False
        self.expire_admin_at_reset = 0
        self.expired_status = 401
        self.resets = 0
        self.tokens: list[str] = []
        # Runs that already ended on the cluster: stop answers 409 and only a read settles them.
        self.ended_unseen: set[str] = set()
        # Runs that never end: stop is refused and every read says running.
        self.stuck: set[str] = set()
        self.experiments_down = False
        self.dataset_tasks = ["fix-git"]
        self.ids = 0

    def new_id(self) -> str:
        self.ids += 1
        return f"00000000-0000-0000-0000-{self.ids:012d}"

    def add_user(self, email: str, name: str) -> None:
        self.users[email] = {"email": email, "name": name, "role": "member"}
        self.passwords[email] = "someone-else-password"

    def handle(self, client: Any, method: str, path: str, body: Any) -> Any:
        self.calls.append((method, path))
        url = urllib.parse.urlsplit(path)
        parts = [urllib.parse.unquote(p) for p in url.path.strip("/").split("/")]
        me = self.signed_in.get(id(client))
        match method, parts:
            case "POST", ["api", "auth", "password", "login"]:
                if self.passwords.get(body["email"]) != body["password"]:
                    raise verify.ApiError(method, path, 401, "refused")
                self.signed_in[id(client)] = body["email"]
                return {"email": body["email"]}
            case "GET", ["api", "auth", "me"]:
                return {"email": me, "role": self.users[me]["role"]}
            case "POST", ["api", "auth", "password"]:
                self.passwords[me] = body["new_password"]
                return None
            case "GET", ["api", "datasets"]:
                return [{"name": "terminal-bench", "version": "2.0"}]
            case "GET", ["api", "datasets", _, _, "tasks"]:
                return [{"name": name} for name in self.dataset_tasks]
            case "POST", ["api", "users"]:
                if body["email"] in self.users:
                    raise verify.ApiError(method, path, 409, "taken")
                self.users[body["email"]] = {k: body[k] for k in ("email", "name", "role")}
                self.passwords[body["email"]] = body["password"]
                return self.users[body["email"]]
            case "GET", ["api", "users"]:
                return [{**u, "sign_in_method": "password"} for u in self.users.values()]
            case "POST", ["api", "users", email, "password"]:
                self.resets += 1
                if self.resets == self.expire_admin_at_reset:
                    del self.signed_in[id(client)]
                    me = None
                if me is None or self.users[me]["role"] != "admin":
                    raise verify.ApiError(method, path, self.expired_status, "signed out")
                self.passwords[email] = body["password"]
                return None
            case "POST", ["api", "experiments"]:
                experiment = {"id": self.new_id(), "name": body["name"], "owner": me}
                self.experiments[experiment["id"]] = experiment
                return experiment
            case "GET", ["api", "experiments"]:
                if self.experiments_down:
                    raise verify.ApiError(method, path, 503, "unavailable")
                return list(self.experiments.values())
            case "DELETE", ["api", "experiments", experiment_id]:
                runs = [r for r in self.runs.values() if r["experiment_id"] == experiment_id]
                if any(r["status"] not in FINISHED for r in runs):
                    raise verify.ApiError(method, path, 409, "a run is unfinished")
                del self.experiments[experiment_id]
                self.runs = {
                    k: r for k, r in self.runs.items() if r["experiment_id"] != experiment_id
                }
                return None
            case "POST", ["api", "experiments", _, "agents"]:
                self.agent = {"id": self.new_id(), "name": body["name"]}
                return self.agent
            case "GET", ["api", "experiments", _, "agents"]:
                return [self.agent]
            case "PUT", ["api", "me", "api-keys", provider]:
                self.keys.append(provider)
                return {"provider": provider}
            case "GET", ["api", "me", "api-keys"]:
                return [{"provider": key} for key in self.keys]
            case "DELETE", ["api", "me", "api-keys", provider]:
                self.keys.remove(provider)
                return None
            case "GET", ["api", "me", "api-tokens"]:
                return [{"id": token} for token in self.tokens]
            case "DELETE", ["api", "me", "api-tokens", token]:
                self.tokens.remove(token)
                return None
            case "POST", ["api", "runs", run_id, "stop"]:
                if run_id in self.ended_unseen or run_id in self.stuck:
                    raise verify.ApiError(method, path, 409, "cannot stop")
                self.runs[run_id]["status"] = "stopped"
                return self.runs[run_id]
            case "POST", ["api", "runs"]:
                return self.add_run(body["experiment_id"], None)
            case "GET", ["api", "runs"]:
                return list(self.runs.values())
            case "GET", ["api", "runs", run_id]:
                if run_id in self.ended_unseen:
                    self.runs[run_id]["status"] = "completed"
                return self.runs[run_id]
            case "GET", ["api", "runs", _, "results"]:
                return [{"task": "terminal-bench/fix-git"}]
            case "GET", ["api", "runs", _, "problems"]:
                return {"task": "terminal-bench/fix-git", "trial_name": "fix-git__1", "reward": 1}
            case "GET", ["api", "runs", _, "trace"]:
                return {"trace_id": "t", "nodes": [{}]}
            case "POST", ["api", "runs", _, "rollout"]:
                return {"id": "rollout-1"}
            case "GET", ["api", "rollouts", _, "steps", _, step_id]:
                return {"source": "agent" if step_id == "2" else "user"}
            case "POST", ["api", "rollouts", _, "forks"]:
                experiment_id = next(iter(self.runs.values()))["experiment_id"]
                self.add_run(experiment_id, "fork-1")
                return {"id": "fork-1", "status": "queued"}
            case "GET", ["api", "rollouts", rollout_id]:
                return {"id": rollout_id, "status": "completed"}
            case "POST", ["api", "insights", "compare"]:
                observed = {"observed": self.observed}
                groups = [
                    {**g, "withheld": [], "in_progress": [], "fetch_failed": []}
                    for g in body["groups"]
                ]
                for group in groups:
                    group["success_rate"] = observed
                if self.swap_compare_runs:
                    groups[0]["run_ids"], groups[1]["run_ids"] = (
                        groups[1]["run_ids"],
                        groups[0]["run_ids"],
                    )
                return {"comparable": True, "reason": None, "tasks_in_scope": 1, "groups": groups}
            case "POST", ["api", "insights", "compare-reports"]:
                return {"id": "report-1"}
            case "GET", ["api", "insights", "compare-reports", _]:
                return {"id": "report-1"}
        raise AssertionError(f"unexpected call {method} {path}")

    def leave_an_interrupted_run(self) -> None:
        """What a run stopped halfway leaves: its account, a running Run, a key and a token."""
        self.users[ACCOUNT] = {"email": ACCOUNT, "name": verify.ACCOUNT_NAME, "role": "member"}
        self.passwords[ACCOUNT] = "unknown"
        experiment = {"id": self.new_id(), "name": "verify-install old", "owner": ACCOUNT}
        self.experiments[experiment["id"]] = experiment
        self.add_run(experiment["id"], None)["status"] = "running"
        ended = self.add_run(experiment["id"], None)
        ended["status"] = "running"
        self.ended_unseen.add(ended["id"])
        self.keys.append("openrouter")
        self.tokens.append("token-1")

    def add_run(self, experiment_id: str, rollout_id: str | None) -> dict[str, Any]:
        run = {
            "id": self.new_id(),
            "experiment_id": experiment_id,
            "rollout_id": rollout_id,
            "status": "completed",
            "done": 1,
            "resolved": 1,
            "ungraded_trials": 0,
        }
        self.runs[run["id"]] = run
        return run


def run_script(studio: FakeStudio | None = None, **settings: str) -> tuple[int, str]:
    studio = studio or FakeStudio()

    def call(client, method, path, body=None, expect=()):
        try:
            return studio.handle(client, method, path, body)
        except verify.ApiError as error:
            if error.status in expect:
                return None
            raise

    out = io.StringIO()
    with (
        mock.patch.dict(os.environ, {**SETTINGS, **settings}, clear=True),
        mock.patch.object(verify.Client, "call", call),
        mock.patch.object(verify, "POLL_SECONDS", 0),
        contextlib.redirect_stdout(out),
    ):
        code = verify.Verification().run()
    return code, out.getvalue()


class VerifyInstallTest(unittest.TestCase):
    def test_every_step_passes_and_cleanup_leaves_nothing(self) -> None:
        studio = FakeStudio()
        code, out = run_script(studio, VERIFY_PROVIDER_KEY="model-key-secret")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("PASS "), 13, out)
        self.assertEqual((studio.experiments, studio.runs, studio.keys), ({}, {}, []))
        self.assertNotIn("secret", out)

    def test_runs_twice_on_the_same_install(self) -> None:
        studio = FakeStudio()
        for _ in range(2):
            code, out = run_script(studio, VERIFY_PROVIDER_KEY="model-key-secret")
            self.assertEqual(code, 0, out)
        self.assertIn("PASS test account: reused", out)

    def test_an_interrupted_run_is_cleared_before_the_next(self) -> None:
        studio = FakeStudio()
        studio.leave_an_interrupted_run()
        code, out = run_script(studio)
        self.assertEqual(code, 0, out)
        self.assertIn(
            "PASS test account: reused verify-install@example.com, cleared 1 Experiment,", out
        )
        self.assertEqual(
            (studio.experiments, studio.runs, studio.keys, studio.tokens), ({}, {}, [], [])
        )

    def test_a_run_that_never_ends_still_leaves_no_key_or_token(self) -> None:
        studio = FakeStudio()
        studio.leave_an_interrupted_run()
        stuck = next(r for r in studio.runs.values() if r["id"] not in studio.ended_unseen)
        studio.stuck.add(stuck["id"])
        code, out = run_script(studio)
        self.assertEqual(code, 1)
        self.assertIn(f"FAIL cleanup: Run {stuck['id']} did not end", out)
        self.assertEqual((studio.keys, studio.tokens), ([], []))

    def test_an_unreadable_experiment_list_still_leaves_no_key_or_token(self) -> None:
        studio = FakeStudio()
        studio.leave_an_interrupted_run()
        studio.experiments_down = True
        code, out = run_script(studio)
        self.assertEqual(code, 1)
        self.assertIn("FAIL cleanup: GET /api/experiments answered 503", out)
        self.assertEqual((studio.keys, studio.tokens), ([], []))

    def test_cleanup_signs_the_admin_in_again_when_the_session_expired(self) -> None:
        logins = []
        # 403 is how a local SQLite install answers an expired session (its demo user).
        for expire_at, status in ((0, 401), (2, 401), (2, 403)):
            studio = FakeStudio()
            studio.expire_admin_at_reset = expire_at
            studio.expired_status = status
            code, out = run_script(studio)
            self.assertEqual(code, 0, out)
            self.assertIn("PASS cleanup", out)
            logins.append(studio.calls.count(("POST", "/api/auth/password/login")))
        self.assertEqual(studio.resets, 3)
        self.assertEqual(logins[1:], [logins[0] + 1] * 2)

    def test_a_compare_answering_other_runs_fails(self) -> None:
        studio = FakeStudio()
        studio.swap_compare_runs = True
        code, out = run_script(studio, VERIFY_PROVIDER_KEY="model-key-secret")
        self.assertEqual(code, 1)
        self.assertIn("FAIL compare: answered other groups", out)
        self.assertNotIn(("POST", "/api/insights/compare-reports"), studio.calls)

    def test_without_a_model_key_the_model_steps_are_skipped(self) -> None:
        code, out = run_script()
        self.assertEqual(code, 0, out)
        for step in ("run", "score", "trace", "fork", "compare"):
            self.assertIn(f"SKIP {step}: VERIFY_PROVIDER_KEY is not set", out)

    def test_a_missing_task_starts_no_run(self) -> None:
        studio = FakeStudio()
        studio.dataset_tasks = []
        code, out = run_script(studio, VERIFY_PROVIDER_KEY="model-key-secret")
        self.assertEqual(code, 1)
        self.assertIn("FAIL datasets", out)
        self.assertIn("SKIP run: datasets did not pass", out)
        self.assertNotIn(("POST", "/api/runs"), studio.calls)
        self.assertIn("PASS cleanup", out)

    def test_a_compare_without_results_fails_and_saves_no_report(self) -> None:
        studio = FakeStudio()
        studio.observed = 0
        code, out = run_script(studio, VERIFY_PROVIDER_KEY="model-key-secret")
        self.assertEqual(code, 1)
        self.assertIn("FAIL compare: group original has no results", out)
        self.assertNotIn(("POST", "/api/insights/compare-reports"), studio.calls)
        self.assertIn("PASS cleanup", out)
        self.assertEqual((studio.experiments, studio.keys), ({}, []))

    def test_someone_elses_account_is_left_alone(self) -> None:
        studio = FakeStudio()
        studio.add_user(ACCOUNT, "Someone")
        code, out = run_script(studio)
        self.assertEqual(code, 1)
        self.assertIn("FAIL test account", out)
        self.assertIn("SKIP cleanup", out)
        self.assertEqual(studio.passwords[ACCOUNT], "someone-else-password")


if __name__ == "__main__":
    unittest.main()
