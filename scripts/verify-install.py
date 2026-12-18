#!/usr/bin/env python3
"""Walks an installed Agent Studio through what a user does, from first admin to Compare.

Prints one line per step, `PASS <step>`, `FAIL <step>` or `SKIP <step>`, and exits 1 if a step
failed. Works on any install (Helm, Compose, `make dev`), since it only talks to the HTTP API.

Settings, all from environment variables (passwords and keys are never printed):
  STUDIO_URL               Address of the install. Default http://localhost:8000.
  STUDIO_ADMIN_EMAIL       The first admin (INITIAL_ADMIN_EMAIL of the install).
  STUDIO_ADMIN_PASSWORD    Its current password.
  VERIFY_PROVIDER_KEY      Model key the test account registers to run. Without it the steps
                           that call a model (Run, score, Trace, Fork, Compare) are skipped.
  VERIFY_PROVIDER          Provider of that key. Default openrouter.
  VERIFY_MODEL             Model to run. Default openrouter/openai/gpt-4.1-mini.
  VERIFY_DATASET           Dataset, version and task to run. Default terminal-bench, 2.0, fix-git.
  VERIFY_DATASET_VERSION
  VERIFY_TASK
  VERIFY_RUN_TIMEOUT       Seconds to wait for a Run or a fork to end. Default 3600.
  VERIFY_ACCOUNT_EMAIL     Test account. Default verify-install@example.com.

The test account is created once and kept, since Agent Studio cannot delete accounts. Each run
resets its password and, at the end, deletes its model keys, API tokens and Experiments, with the
Agents, Runs and Compare reports in them. Fork records (rollouts) stay, as there is no way to
delete them. Run one at a time per install and test account: a second run resets the account's
password and deletes what the first one made.

Run: STUDIO_ADMIN_EMAIL=... STUDIO_ADMIN_PASSWORD=... python3 scripts/verify-install.py
"""

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

EXPERIMENT_PREFIX = "verify-install"
ACCOUNT_NAME = "Verify install"
TERMINAL_RUN = {"completed", "failed", "stopped"}
TERMINAL_ROLLOUT = {"completed", "failed"}
POLL_SECONDS = 15


class StepFailed(Exception):
    pass


class ApiError(StepFailed):
    def __init__(self, method: str, path: str, status: int, body: str) -> None:
        super().__init__(f"{method} {path} answered {status}: {body[:300]}")
        self.status = status


class Client:
    """One signed-in browser: keeps its own cookies, so `Secure` cookies work over plain http."""

    def __init__(self, base_url: str, secrets_to_hide: list[str]) -> None:
        self.base_url = base_url.rstrip("/")
        self.cookies: dict[str, str] = {}
        self.secrets_to_hide = secrets_to_hide

    def call(self, method: str, path: str, body: Any = None, expect: tuple[int, ...] = ()) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if self.cookies:
            request.add_header("Cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                status, raw, headers = response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            status, raw, headers = error.code, error.read(), error.headers
        except urllib.error.URLError as error:
            raise StepFailed(
                f"{method} {path}: cannot reach {self.base_url} ({error.reason})"
            ) from None
        for header in headers.get_all("Set-Cookie") or []:
            name, _, value = header.split(";", 1)[0].partition("=")
            self.cookies[name.strip()] = value.strip()
        text = raw.decode(errors="replace")
        if status >= 400 and status not in expect:
            raise ApiError(method, path, status, self.hide(text))
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def hide(self, text: str) -> str:
        for value in self.secrets_to_hide:
            if value:
                text = text.replace(value, "***")
        return text

    def sign_in(self, email: str, password: str) -> Any:
        self.cookies.clear()
        return self.call("POST", "/api/auth/password/login", {"email": email, "password": password})

    def sign_in_refused(self, email: str, password: str) -> bool:
        probe = Client(self.base_url, self.secrets_to_hide)
        try:
            probe.sign_in(email, password)
        except ApiError as error:
            if error.status == 401:
                return True
            raise
        return False


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        sys.exit(f"Set {name}.")
    return value


def new_password() -> str:
    return secrets.token_urlsafe(18)


def quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def wait_for(what: str, read: Any, done: Any, timeout: float) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if done(value):
            return value
        if time.monotonic() > deadline:
            raise StepFailed(f"{what} did not end within {int(timeout)} seconds")
        time.sleep(POLL_SECONDS)


class Verification:
    def __init__(self) -> None:
        self.url = env("STUDIO_URL", "http://localhost:8000")
        self.admin_email = env("STUDIO_ADMIN_EMAIL")
        self.admin_password = env("STUDIO_ADMIN_PASSWORD")
        self.provider_key = os.environ.get("VERIFY_PROVIDER_KEY", "")
        self.provider = env("VERIFY_PROVIDER", "openrouter")
        self.model = env("VERIFY_MODEL", "openrouter/openai/gpt-4.1-mini")
        self.dataset = env("VERIFY_DATASET", "terminal-bench")
        self.dataset_version = env("VERIFY_DATASET_VERSION", "2.0")
        self.task = env("VERIFY_TASK", "fix-git")
        self.run_timeout = float(env("VERIFY_RUN_TIMEOUT", "3600"))
        self.account = env("VERIFY_ACCOUNT_EMAIL", "verify-install@example.com").lower()
        self.passwords = [new_password() for _ in range(3)]
        hidden = [self.admin_password, self.provider_key, *self.passwords]
        self.admin = Client(self.url, hidden)
        self.user = Client(self.url, hidden)
        self.results: list[tuple[str, str]] = []
        self.state: dict[str, Any] = {}

    def step(self, name: str, action: Any, needs: tuple[str, ...] = (), skip: str = "") -> None:
        blocked = [n for n, outcome in self.results if n in needs and outcome != "PASS"]
        if skip or blocked:
            reason = skip or f"{', '.join(blocked)} did not pass"
            self.report("SKIP", name, reason)
            return
        try:
            detail = action()
        except StepFailed as error:
            self.report("FAIL", name, self.admin.hide(str(error)))
            return
        except Exception as error:  # noqa: BLE001  a broken answer fails the step, not the script
            self.report("FAIL", name, self.admin.hide(f"{type(error).__name__}: {error}"))
            return
        self.report("PASS", name, detail or "")

    def report(self, outcome: str, name: str, detail: str) -> None:
        self.results.append((name, outcome))
        print(f"{outcome} {name}" + (f": {detail}" if detail else ""), flush=True)

    def run(self) -> int:
        no_key = "" if self.provider_key else "VERIFY_PROVIDER_KEY is not set"
        self.step("first admin", self.first_admin)
        self.step("datasets", self.datasets, needs=("first admin",))
        self.step("test account", self.test_account, needs=("first admin",))
        self.step("login", self.login, needs=("test account",))
        self.step("password change", self.password_change, needs=("login",))
        self.step("admin password reset", self.password_reset, needs=("password change",))
        self.step("agent registration", self.agent_registration, needs=("admin password reset",))
        self.step("run", self.submit_run, needs=("datasets", "agent registration"), skip=no_key)
        self.step("score", self.score, needs=("run",), skip=no_key)
        self.step("trace", self.trace, needs=("score",), skip=no_key)
        self.step("fork", self.fork, needs=("trace",), skip=no_key)
        self.step("compare", self.compare, needs=("fork",), skip=no_key)
        owned = "" if self.state.get("owned") else "the test account was not taken"
        self.step("cleanup", self.cleanup, needs=("first admin",), skip=owned)
        failed = sum(outcome == "FAIL" for _, outcome in self.results)
        skipped = sum(outcome == "SKIP" for _, outcome in self.results)
        passed = len(self.results) - failed - skipped
        print(f"{passed} passed, {failed} failed, {skipped} skipped")
        return 1 if failed else 0

    def first_admin(self) -> str:
        self.admin.sign_in(self.admin_email, self.admin_password)
        me = self.admin.call("GET", "/api/auth/me")
        if me.get("role") != "admin":
            raise StepFailed(f"{self.admin_email} signed in with role {me.get('role')}, not admin")
        return f"{self.admin_email} signs in as admin"

    def datasets(self) -> str:
        listed = self.admin.call("GET", "/api/datasets?all=true")
        if self.dataset not in {d["name"] for d in listed}:
            raise StepFailed(f"{self.dataset} is not among {len(listed)} datasets")
        path = f"/api/datasets/{self.dataset}/{quote(self.dataset_version)}/tasks"
        tasks = {t["name"] for t in self.admin.call("GET", path)}
        if self.task not in tasks:
            raise StepFailed(f"{self.dataset} {self.dataset_version} has no task {self.task}")
        return f"{len(listed)} datasets, {self.task} in {self.dataset} {self.dataset_version}"

    def test_account(self) -> str:
        body = {"email": self.account, "name": ACCOUNT_NAME, "role": "member"}
        body["password"] = self.passwords[0]
        created = self.admin.call("POST", "/api/users", body, expect=(409,))
        if isinstance(created, dict) and created.get("email") == self.account:
            self.state["owned"] = True
            return f"created {self.account}"
        # Kept from an earlier run: give it a known password and clear what that run left. Any
        # other account with this email is someone's, so it is left alone.
        found = [u for u in self.admin.call("GET", "/api/users") if u["email"] == self.account]
        ours = {"name": ACCOUNT_NAME, "role": "member", "sign_in_method": "password"}
        if not found or any(found[0].get(k) != v for k, v in ours.items()):
            raise StepFailed(
                f"{self.account} is an account this script did not create;"
                " set VERIFY_ACCOUNT_EMAIL to an unused address"
            )
        self.state["owned"] = True
        self.reset_password(self.passwords[0])
        self.user.sign_in(self.account, self.passwords[0])
        left = self.clear_test_data()
        return f"reused {self.account}" + (f", cleared {left}" if left else "")

    def reset_password(self, password: str) -> None:
        path = f"/api/users/{quote(self.account)}/password"
        self.admin.call("POST", path, {"password": password})

    def login(self) -> str:
        self.user.sign_in(self.account, self.passwords[0])
        me = self.user.call("GET", "/api/auth/me")
        if me.get("email") != self.account:
            raise StepFailed(f"signed in as {me.get('email')}")
        return f"{self.account} signs in with a password"

    def password_change(self) -> str:
        body = {"current_password": self.passwords[0], "new_password": self.passwords[1]}
        self.user.call("POST", "/api/auth/password", body)
        self.user.sign_in(self.account, self.passwords[1])
        if not self.user.sign_in_refused(self.account, self.passwords[0]):
            raise StepFailed("the old password still signs in")
        return "the new password signs in, the old one is refused"

    def password_reset(self) -> str:
        self.reset_password(self.passwords[2])
        if not self.user.sign_in_refused(self.account, self.passwords[1]):
            raise StepFailed("the password before the reset still signs in")
        self.user.sign_in(self.account, self.passwords[2])
        return "the admin's password signs in, the one before is refused"

    def agent_registration(self) -> str:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        experiment = self.user.call(
            "POST", "/api/experiments", {"name": f"{EXPERIMENT_PREFIX} {stamp}", "notify": False}
        )
        self.state["experiment"] = experiment["id"]
        agent = self.user.call(
            "POST",
            f"/api/experiments/{experiment['id']}/agents",
            {"name": f"{EXPERIMENT_PREFIX}-{stamp}", "runtime": "terminus-2"},
        )
        self.state["agent"] = agent["id"]
        listed = self.user.call("GET", f"/api/experiments/{experiment['id']}/agents")
        if agent["id"] not in {a["id"] for a in listed}:
            raise StepFailed("the Agent is not listed in its Experiment")
        return f"Agent {agent['name']} in Experiment {experiment['name']}"

    def submit_run(self) -> str:
        self.user.call("PUT", f"/api/me/api-keys/{self.provider}", {"api_key": self.provider_key})
        run = self.user.call(
            "POST",
            "/api/runs",
            {
                "experiment_id": self.state["experiment"],
                "agent_id": self.state["agent"],
                "model": self.model,
                "dataset": self.dataset,
                "dataset_version": self.dataset_version,
                "task_names": [self.task],
                "n_concurrent_trials": 1,
                "run_name": f"{EXPERIMENT_PREFIX} run",
            },
        )
        self.state["run"] = run["id"]
        run = self.wait_for_run(run["id"])
        if run["status"] != "completed":
            raise StepFailed(f"Run {run['id']} ended {run['status']}")
        return f"Run {run['id']} completed"

    def wait_for_run(self, run_id: str) -> Any:
        return wait_for(
            f"Run {run_id}",
            lambda: self.user.call("GET", f"/api/runs/{run_id}"),
            lambda run: run["status"] in TERMINAL_RUN,
            self.run_timeout,
        )

    def score(self) -> str:
        run = self.user.call("GET", f"/api/runs/{self.state['run']}")
        if run["done"] < 1 or run.get("ungraded_trials"):
            raise StepFailed(f"{run['done']} graded, {run.get('ungraded_trials')} ungraded")
        rows = self.user.call("GET", f"/api/runs/{self.state['run']}/results")
        if not rows:
            raise StepFailed("the Run has no graded task")
        task = quote(rows[0]["task"])
        problem = self.user.call("GET", f"/api/runs/{self.state['run']}/problems?task={task}")
        if problem.get("reward") is None:
            raise StepFailed(f"task {problem['task']} has no reward")
        self.state["trial"] = problem["trial_name"]
        return f"{run['resolved']}/{run['done']} resolved, reward {problem['reward']}"

    def trace(self) -> str:
        trial = quote(self.state["trial"])
        trace = self.user.call("GET", f"/api/runs/{self.state['run']}/trace?trial={trial}")
        if not trace.get("trace_id") or not trace.get("nodes"):
            raise StepFailed("the trial has no trace spans")
        return f"{len(trace['nodes'])} spans"

    def fork(self) -> str:
        trial = quote(self.state["trial"])
        rollout = self.user.call("POST", f"/api/runs/{self.state['run']}/rollout?trial={trial}")
        point = self.first_agent_step(rollout["id"])
        fork = self.user.call(
            "POST", f"/api/rollouts/{rollout['id']}/forks", {"forked_from": point}
        )
        fork = wait_for(
            f"fork {fork['id']}",
            lambda: self.user.call("GET", f"/api/rollouts/{fork['id']}"),
            lambda found: found["status"] in TERMINAL_ROLLOUT,
            self.run_timeout,
        )
        runs = self.user.call("GET", "/api/runs")
        fork_runs = [r for r in runs if r.get("rollout_id") == fork["id"]]
        if not fork_runs:
            raise StepFailed(f"no Run for fork {fork['id']}")
        fork_run = self.wait_for_run(fork_runs[0]["id"])
        if fork["status"] != "completed" or fork_run["status"] != "completed":
            raise StepFailed(f"fork ended {fork['status']}, its Run {fork_run['status']}")
        self.state["fork_run"] = fork_run["id"]
        return f"forked at step {point['step_id']}, fork Run {fork_run['id']} completed"

    def first_agent_step(self, rollout_id: str) -> dict[str, int]:
        for step_id in range(1, 20):
            path = f"/api/rollouts/{rollout_id}/steps/0/{step_id}"
            step = self.user.call("GET", path, expect=(404, 422))
            if isinstance(step, dict) and step.get("source") == "agent":
                return {"part": 0, "step_id": step_id}
        raise StepFailed("the trial's record has no agent step to fork from")

    def compare(self) -> str:
        groups = [
            {"name": "original", "run_ids": [self.state["run"]]},
            {"name": "fork", "run_ids": [self.state["fork_run"]]},
        ]
        result = self.user.call("POST", "/api/insights/compare", {"groups": groups})
        if not result["comparable"] or result["tasks_in_scope"] < 1:
            raise StepFailed(f"not comparable: {result['reason']}")
        answered = [(g["name"], g["run_ids"]) for g in result["groups"]]
        if answered != [(g["name"], g["run_ids"]) for g in groups]:
            raise StepFailed(f"answered other groups: {answered}")
        for group in result["groups"]:
            held = group["withheld"] or group["in_progress"] or group["fetch_failed"]
            if held or group["success_rate"]["observed"] < 1:
                raise StepFailed(f"group {group['name']} has no results: {held}")
        report = self.user.call(
            "POST",
            "/api/insights/compare-reports",
            {
                "experiment_id": self.state["experiment"],
                "title": f"{EXPERIMENT_PREFIX} report",
                "primary_metric": "success_rate",
                "groups": groups,
                "base_group": 0,
            },
        )
        self.user.call("GET", f"/api/insights/compare-reports/{report['id']}")
        return f"{result['tasks_in_scope']} task(s) compared, report saved"

    def cleanup(self) -> str:
        # A long Run or a failed step may have left the sessions signed out.
        try:
            self.reset_password(self.passwords[2])
        except ApiError as error:
            # 403 too: a local SQLite install serves an expired session as its read-only demo user.
            if error.status not in (401, 403):
                raise
            self.admin.sign_in(self.admin_email, self.admin_password)
            self.reset_password(self.passwords[2])
        self.user.sign_in(self.account, self.passwords[2])
        self.clear_test_data()
        left = self.test_experiments()
        if left:
            raise StepFailed(f"{len(left)} test Experiment(s) left")
        if self.user.call("GET", "/api/me/api-keys") or self.user.call("GET", "/api/me/api-tokens"):
            raise StepFailed("model keys or API tokens left on the test account")
        return "deleted the test Experiments, Agents, Runs, reports, keys and tokens"

    def test_experiments(self) -> list[Any]:
        return [
            e
            for e in self.user.call("GET", "/api/experiments")
            if e["owner"] == self.account and e["name"].startswith(EXPERIMENT_PREFIX)
        ]

    def clear_test_data(self) -> str:
        experiments: list[Any] = []
        # Keys and tokens go even when a Run will not end, so no credential stays on the account.
        try:
            experiments = self.test_experiments()
            self.clear_experiments(experiments)
        finally:
            keys = self.user.call("GET", "/api/me/api-keys")
            for key in keys:
                self.user.call("DELETE", f"/api/me/api-keys/{quote(key['provider'])}")
            tokens = self.user.call("GET", "/api/me/api-tokens")
            for token in tokens:
                self.user.call("DELETE", f"/api/me/api-tokens/{token['id']}")
        counts = [(len(experiments), "Experiment"), (len(keys), "key"), (len(tokens), "token")]
        return ", ".join(f"{n} {word}{'s' if n > 1 else ''}" for n, word in counts if n)

    def clear_experiments(self, experiments: list[Any]) -> None:
        ids = {e["id"] for e in experiments}
        runs = [r for r in self.user.call("GET", "/api/runs") if r["experiment_id"] in ids]
        for run in runs:
            if run["status"] not in TERMINAL_RUN:
                self.user.call("POST", f"/api/runs/{run['id']}/stop", expect=(409,))
        for run in runs:
            if run["status"] not in TERMINAL_RUN:
                self.wait_for_run(run["id"])
        for experiment in experiments:
            self.user.call("DELETE", f"/api/experiments/{experiment['id']}")


if __name__ == "__main__":
    sys.exit(Verification().run())
