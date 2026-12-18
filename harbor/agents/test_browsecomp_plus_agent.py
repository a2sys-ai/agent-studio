#!/usr/bin/env python3
"""Offline test that the official BrowseComp-Plus agent adapter fits harbor 0.25.0.

The launcher runs as a real process in a temp official layout with a fake `searcher/`, against a
fake OpenAI-compatible server. SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_browsecomp_plus_agent.py
"""

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Step

from agents import browsecomp_plus_agent as bcp

# Files of texttron/BrowseComp-Plus `046949032b0328319cc9a02663a759ec601d9402`.
OFFICIAL_SHA256 = {
    "glm_zai_client.py": "f387954eee6b7f59691eb492b86afbaaafee9d610689a45183e6aa6471910aff",
    "prompts.py": "3d3494557870ff4442b2be077ab16faad4e1bcbc2279267337f265286ca724aa",
    "utils.py": "3a6d9bc4956deeafce4a4515c9d025e3bf1d3e1dbc97945413b84e87d2bc3e8f",
    "LICENSE": "a580afd0716e99a1c43fb297a950620a55980305aae9fcd236141101a7e21803",
}

MODEL = "litellm_proxy/example/glm-5.3-flash"
MODEL_ID = "example/glm-5.3-flash"
KEY = "sk-test"
QUESTION = 'Who wrote "it", and when?'
PROMPT = bcp.prompts.format_query(QUESTION, bcp.QUERY_TEMPLATE)
INSTRUCTION = f"{PROMPT}\n\n{bcp.RESPONSE_NOTE}\n"
HITS = [
    {"docid": "11", "score": 9.5, "text": "first"},
    {"docid": "22", "score": 8.25, "text": "s"},
]

# Query that makes the fake searcher raise.
FAILING_QUERY = "make the searcher fail"

# Stands in for the official searcher package in the task image, with only what `main` calls.
FAKE_SEARCHERS = f"""
import enum

class FakeBM25:
    search_type = "BM25"

    @classmethod
    def parse_args(cls, parser):
        parser.add_argument("--index-path", required=True)

    def __init__(self, args):
        self.args = args

    def search_description(self, k):
        return f"Search, top-{{k}}"

    def search(self, query, k=10):
        if query == "{FAILING_QUERY}":
            raise RuntimeError("index unavailable")
        return [dict(hit) for hit in {HITS!r}][:k]


class SearcherType(enum.Enum):
    BM25 = "bm25"

    @classmethod
    def get_choices(cls):
        return ["bm25"]

    @classmethod
    def get_searcher_class(cls, name):
        return FakeBM25
"""

# Stands in for the tokenizer that trims snippets; one character is one token.
FAKE_TRANSFORMERS = """
class _Tokenizer:
    def encode(self, text, add_special_tokens=False):
        return list(text)

    def decode(self, tokens, skip_special_tokens=True):
        return "".join(tokens)


class AutoTokenizer:
    @staticmethod
    def from_pretrained(name):
        return _Tokenizer()
"""

failures: list[str] = []


def _completion(finish: str, content: str | None, query: str | None) -> dict:
    message: dict = {"role": "assistant", "content": content}
    if query is not None:
        message["tool_calls"] = [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "search", "arguments": json.dumps({"query": query})},
            }
        ]
    return {
        "id": f"chatcmpl-{finish}",
        "object": "chat.completion",
        "created": 0,
        "model": MODEL_ID,
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
    }


class FakeModel:
    """OpenAI-compatible chat completions server that records requests and Authorization."""

    def __init__(self, replies: list[dict]) -> None:
        self.requests: list[dict] = []
        self.auth: list[str] = []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                model.requests.append({"path": self.path, **body})
                model.auth.append(self.headers.get("Authorization", ""))
                reply = json.dumps(replies[len(model.requests) - 1]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *_: object) -> None:
                return

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()


def _run_launcher(
    replies: list[dict], options: list[str] | None = None
) -> tuple[FakeModel, Path, subprocess.CompletedProcess]:
    """Runs the launcher as a real process in a temp official layout. (model, log dir, result)."""
    root = Path(tempfile.mkdtemp())
    (root / "search_agent").mkdir()
    for name in bcp.OFFICIAL_FILES:
        shutil.copy(bcp.OFFICIAL_DIR / name, root / "search_agent" / name)
    (root / "searcher" / "searchers").mkdir(parents=True)
    (root / "searcher" / "__init__.py").write_text("")
    (root / "searcher" / "searchers" / "__init__.py").write_text(FAKE_SEARCHERS)
    (root / "stubs").mkdir()
    (root / "stubs" / "transformers.py").write_text(FAKE_TRANSFORMERS)
    logs = root / "logs"
    question = root / "question.txt"
    question.write_text(QUESTION)
    paths = {
        "SEARCH_AGENT_DIR": root / "search_agent",
        "INDEX_PATH": root / "index",
        "LOG_DIR": logs,
        "RUN_DIR": logs / "browsecomp-plus-run",
        "CALLS_LOG": logs / bcp.CALLS_LOG,
        "REQUEST_PATH": logs / bcp.REQUEST_FILE,
        "SEARCH_LOG": logs / "browsecomp-plus-searches.jsonl",
        "RESPONSE_PATH": root / "response.txt",
    }
    patch = (
        "import runpy, sys; "
        "g = runpy.run_path(sys.argv[1], run_name='bcp')['main'].__globals__; "
        f"g.update({ {name: str(path) for name, path in paths.items()}!r}); "
        "g['main'](sys.argv[2], sys.argv[3], sys.argv[4:])"
    )
    model = FakeModel(replies)
    env = {
        **os.environ,
        "OPENAI_API_KEY": KEY,
        "OPENAI_BASE_URL": model.base_url,
        "PYTHONPATH": str(root / "stubs"),
    }
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                patch,
                str(bcp.LAUNCHER),
                str(question),
                MODEL_ID,
                *(options or []),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        model.close()
    return model, root, result


class FakeEnvironment:
    """The task container. Records commands, their env and uploaded files."""

    def __init__(self) -> None:
        self.commands: list[tuple[str, dict]] = []
        self.uploads: dict[str, str] = {}

    async def exec(self, command: str, env: dict | None = None, **_: object) -> ExecResult:
        self.commands.append((command, env or {}))
        return ExecResult(stdout="", stderr="", return_code=0)

    async def upload_file(self, source_path, target_path: str) -> None:
        self.uploads[target_path] = Path(source_path).read_text()


def _agent(logs: Path) -> bcp.BrowseCompPlusAgent:
    # Key and address arrive through `agents[].env`, which harbor passes as `extra_env`.
    return bcp.BrowseCompPlusAgent(
        logs_dir=logs,
        model_name=MODEL,
        extra_env={"OPENAI_API_KEY": KEY, "OPENAI_BASE_URL": "http://gateway/v1"},
    )


def _check_launcher() -> Path | None:
    """Returns the log directory of the official `main` run, or None when it did not call the
    model twice."""
    model, root, result = _run_launcher(
        [
            _completion("tool_calls", None, "who wrote it"),
            _completion("stop", "Exact Answer: Kim", None),
        ]
    )
    if result.returncode != 0:
        failures.append(f"launcher 가 실패했다: {result.stderr[-2000:]}")
        return None
    if len(model.requests) != 2:
        failures.append(f"모델을 두 번 부르지 않았다: {len(model.requests)}")
        return None
    first = model.requests[0]
    if first["path"] != "/v1/chat/completions" or model.auth[0] != f"Bearer {KEY}":
        failures.append(f"게이트웨이 주소와 키로 가지 않았다: {first['path']}, {model.auth[0]}")
    if first["model"] != MODEL_ID:
        failures.append(f"모델 id 가 다르다: {first['model']!r}")
    if first["messages"] != [{"role": "user", "content": PROMPT}]:
        failures.append(f"첫 요청이 공식 지시문 하나가 아니다: {first['messages']}")
    if [t["function"]["name"] for t in first["tools"]] != ["search"]:
        failures.append(f"도구가 search 하나가 아니다: {first['tools']}")
    if first["max_tokens"] != 20000:
        failures.append(f"출력 토큰 예산이 공식 기본값이 아니다: {first['max_tokens']}")
    shaped = [{"docid": h["docid"], "score": h["score"], "snippet": h["text"]} for h in HITS]
    tool_reply = model.requests[1]["messages"][-1]
    if tool_reply.get("role") != "tool" or tool_reply.get("content") != json.dumps(
        shaped, indent=2
    ):
        failures.append(f"검색 결과가 공식 모양으로 가지 않았다: {tool_reply}")

    logs = root / "logs"
    searches = [json.loads(line) for line in (logs / "browsecomp-plus-searches.jsonl").open()]
    if searches != [{"query": "who wrote it", "docids": ["11", "22"]}]:
        failures.append(f"검색 기록이 MCP 서버의 기록과 다르다: {searches}")
    if (root / "response.txt").read_text() != "Exact Answer: Kim":
        failures.append("마지막 출력이 응답 파일로 가지 않았다")
    runs = list((logs / "browsecomp-plus-run").glob("run_*.json"))
    if len(runs) != 1 or json.loads(runs[0].read_text())["status"] != "completed":
        failures.append(f"공식 run 기록이 하나의 completed 가 아니다: {runs}")
    request = json.loads((logs / bcp.REQUEST_FILE).read_text())
    if request["calls"] != 2 or request["messages"] != model.requests[1]["messages"]:
        failures.append(f"마지막 요청이 두 번째 호출의 것으로 남지 않았다: {request['calls']}")
    if sorted(p.name for p in logs.iterdir() if p.name.endswith(".partial")):
        failures.append("요청 기록의 임시 파일이 남았다")
    # A call line holds only the messages after the previous call; joined they are what it sent.
    lines = [json.loads(line) for line in (logs / bcp.CALLS_LOG).read_text().splitlines()]
    if [(line.get("input_continues")) for line in lines] != [False, True]:
        failures.append(
            f"호출 줄의 잇는지 표시가 다르다: {[line.get('input_continues') for line in lines]}"
        )
    elif lines[0]["input"] != model.requests[0]["messages"] or (
        lines[0]["input"] + lines[1]["input"] != model.requests[1]["messages"]
    ):
        failures.append(f"호출 줄의 새 messages 를 이은 값이 보낸 것과 다르다: {lines}")

    # Calls where the searcher raised count too, like the official `tool_call_counts`.
    _, failed, result = _run_launcher(
        [
            _completion("tool_calls", None, FAILING_QUERY),
            _completion("stop", "Exact Answer: Kim", None),
        ]
    )
    failed_logs = failed / "logs"
    failed_searches = (
        [json.loads(line) for line in (failed_logs / "browsecomp-plus-searches.jsonl").open()]
        if (failed_logs / "browsecomp-plus-searches.jsonl").exists()
        else []
    )
    failed_runs = list((failed_logs / "browsecomp-plus-run").glob("run_*.json"))
    counts = json.loads(failed_runs[0].read_text())["tool_call_counts"] if failed_runs else None
    if result.returncode != 0 or failed_searches != [{"query": FAILING_QUERY, "docids": []}]:
        failures.append(f"예외를 낸 검색이 기록에 남지 않았다: {failed_searches}")
    elif counts != {"search": len(failed_searches)}:
        failures.append(f"검색 기록 수가 공식 tool_call_counts 와 다르다: {counts}")

    # The output budget covers the whole conversation, so the first `max_tokens` is that value.
    options = bcp.official_args(["max_tokens=40000", "temperature=0.6"])
    tuned, _, result = _run_launcher([_completion("stop", "Exact Answer: Kim", None)], options)
    sent = tuned.requests[0] if tuned.requests else {}
    if result.returncode != 0 or (sent.get("max_tokens"), sent.get("temperature")) != (40000, 0.6):
        failures.append(f"고른 공식 인자로 돌지 않았다: {sent}, {result.stderr[-500:]}")

    # Ending on output budget or iteration limit is not `stop`, so no response file is written.
    _, unfinished, result = _run_launcher([_completion("length", "Exact Answer: half", None)])
    if result.returncode != 0 or (unfinished / "response.txt").exists():
        failures.append(f"끝나지 않은 run 의 출력을 응답으로 썼다: {result.stderr[-500:]}")
    return logs


def _check_agent(launcher_logs: Path | None) -> None:
    try:
        bcp.official_question("another task")
        failures.append("응답 파일 문단이 없는 지시문으로 시작했다")
    except ValueError:
        pass
    other = bcp.prompts.format_query(QUESTION, "QUERY_TEMPLATE")
    try:
        bcp.official_question(f"{other}\n\n{bcp.RESPONSE_NOTE}")
        failures.append("공식 템플릿이 다른 지시문으로 시작했다")
    except ValueError:
        pass

    logs = Path(tempfile.mkdtemp())
    environment = FakeEnvironment()
    agent = _agent(logs)
    asyncio.run(agent.install(environment))
    for name in bcp.OFFICIAL_FILES:
        uploaded = environment.uploads.get(f"{bcp.SEARCH_AGENT_DIR}/{name}")
        if uploaded != (bcp.OFFICIAL_DIR / name).read_text():
            failures.append(f"공식 파일 {name} 을 공식 배치로 올리지 않았다")
    if environment.uploads.get(bcp.LAUNCHER_PATH) != bcp.LAUNCHER.read_text():
        failures.append("launcher 를 과제 컨테이너에 올리지 않았다")

    environment = FakeEnvironment()
    asyncio.run(agent.run(INSTRUCTION, environment, AgentContext()))
    if environment.uploads.get(bcp.QUESTION_PATH) != QUESTION:
        failures.append(f"공식 질문을 올리지 않았다: {environment.uploads}")
    runs = [(c, e) for c, e in environment.commands if bcp.LAUNCHER_PATH in c]
    if len(runs) != 1 or f"{bcp.LAUNCHER_PATH} {bcp.QUESTION_PATH} {MODEL_ID}" not in runs[0][0]:
        failures.append(f"launcher 를 질문과 모델 id 로 부르지 않았다: {environment.commands}")
    elif (runs[0][1].get("OPENAI_API_KEY"), runs[0][1].get("OPENAI_BASE_URL")) != (
        KEY,
        "http://gateway/v1",
    ):
        failures.append(f"키와 주소가 launcher 의 env 에 실리지 않았다: {sorted(runs[0][1])}")

    specs = ["max_tokens=40000", "max_iterations=200", "k=10", "top_p=0.9"]
    tuned = bcp.BrowseCompPlusAgent(logs_dir=logs, model_name=MODEL, config_specs=specs)
    environment = FakeEnvironment()
    asyncio.run(tuned.run(INSTRUCTION, environment, AgentContext()))
    expected = (
        f"{bcp.LAUNCHER_PATH} {bcp.QUESTION_PATH} {MODEL_ID} "
        "--max_tokens 40000 --max-iterations 200 --k 10 --top_p 0.9"
    )
    if not any(expected in command for command, _ in environment.commands):
        failures.append(f"고른 공식 인자가 launcher 명령 끝에 붙지 않았다: {environment.commands}")

    # Unknown names, lines without a value and wrongly typed values are rejected before queueing.
    for bad in (["query_template=QUERY_TEMPLATE"], ["max_tokens"], ["max_tokens=lots"]):
        try:
            bcp.BrowseCompPlusAgent.preflight({"config_specs": bad})
            failures.append(f"preflight 가 잘못된 config_specs 를 받았다: {bad}")
        except ValueError:
            pass
    bcp.BrowseCompPlusAgent.preflight({"config_specs": specs})

    if launcher_logs is None:
        return
    context = AgentContext()
    _agent(launcher_logs).populate_context_post_run(context)
    trajectory = json.loads((launcher_logs / spans.TRAJECTORY_FILE).read_text())
    agent_steps = [s for s in trajectory["steps"] if s.get("source") == "agent"]
    if [s.get("metrics", {}).get("prompt_tokens") for s in agent_steps] != [100, 100]:
        failures.append(f"agent step 의 metrics 가 호출마다 실리지 않았다: {agent_steps}")
    studio = [(s.get("extra") or {}).get(spans.EXTRA_NAMESPACE) or {} for s in agent_steps]
    if [x.get(spans.EXTRA_REQUEST_TOOLS) for x in studio] != [["search"], ["search"]]:
        failures.append(f"호출마다 보낸 tool 이름이 실리지 않았다: {studio}")
    if not all(x.get(spans.EXTRA_START) and x.get(spans.EXTRA_END) for x in studio):
        failures.append(f"호출 구간이 실리지 않았다: {studio}")
    if (context.n_input_tokens, context.n_output_tokens) != (200, 20):
        failures.append(f"토큰 합이 context 에 실리지 않았다: {context}")
    # Each call carries only its new messages, and its span points to the previous call's span.
    sent = [(x.get(spans.EXTRA_INPUT), x.get(spans.EXTRA_INPUT_CONTINUES)) for x in studio]
    if [continues for _, continues in sent] != [False, True] or sent[0][0] != [
        {"role": "user", "content": PROMPT}
    ]:
        failures.append(f"호출마다 보낸 messages 가 새 것만 실리지 않았다: {sent}")
    elif [m["role"] for m in sent[1][0]] != ["assistant", "tool"]:
        failures.append(f"둘째 호출의 새 messages 가 응답과 검색 결과가 아니다: {sent[1][0]}")
    calls = [
        span for span in spans.from_atif(trajectory, "trace", floor=0.0) if span["type"] == "llm"
    ]
    prefixes = [json.loads(span["attrs"]).get(spans.INPUT_PREFIX_SPAN_ID) for span in calls]
    if prefixes != [None, calls[0]["span_id"]] or json.loads(calls[0]["input"]) != sent[0][0]:
        failures.append(f"llm span 이 새 messages 와 앞 span 을 싣지 않았다: {prefixes}")
    if "automationbench" in trajectory.get("notes", "").lower():
        failures.append(f"notes 가 다른 runtime 의 것이다: {trajectory.get('notes')}")

    # A timed-out trial: ATIF covers the saved request, while tokens add up every call read.
    first_call, second_call = (launcher_logs / bcp.CALLS_LOG).read_text().splitlines()
    request = json.loads((launcher_logs / bcp.REQUEST_FILE).read_text())
    request["messages"] = request["messages"][:1]
    request["calls"] = 1
    cases = {
        "둘째 호출 뒤": (f"{first_call}\n{second_call}\n", 200),
        "셋째 줄 중간": (f"{first_call}\n{second_call}\n{second_call[:40]}", 200),
        "첫 호출 뒤": (f"{first_call}\n", 100),
    }
    for case, (calls_text, tokens) in cases.items():
        cut = Path(tempfile.mkdtemp())
        (cut / bcp.CALLS_LOG).write_text(calls_text)
        (cut / bcp.REQUEST_FILE).write_text(json.dumps(request))
        context = AgentContext()
        try:
            _agent(cut).populate_context_post_run(context)
        except Exception as error:
            failures.append(f"끊긴 trial({case})에서 예외가 났다: {error!r}")
            continue
        path = cut / spans.TRAJECTORY_FILE
        steps = json.loads(path.read_text())["steps"] if path.exists() else []
        agent_steps = [s for s in steps if s.get("source") == "agent"]
        if len(agent_steps) != 1 or not agent_steps[0].get("tool_calls"):
            failures.append(f"끊긴 trial({case})의 첫 호출만 ATIF 에 남지 않았다: {steps}")
        if context.n_input_tokens != tokens:
            failures.append(f"끊긴 trial({case})의 토큰 합이 다르다: {context.n_input_tokens}")

    # A call that spent its output budget on reasoning keeps it and is not labelled "Tool call".
    thinking = _completion("length", None, None)
    thinking["choices"][0]["message"]["reasoning_content"] = "검색하기 전에 기억으로 풀어 본다"
    spent = Path(tempfile.mkdtemp())
    (spent / bcp.CALLS_LOG).write_text(
        json.dumps({"tools": ["search"], "response": thinking, "window": [1.0, 2.0]}) + "\n"
    )
    (spent / bcp.REQUEST_FILE).write_text(json.dumps(request))
    _agent(spent).populate_context_post_run(AgentContext())
    path = spent / spans.TRAJECTORY_FILE
    steps = json.loads(path.read_text())["steps"] if path.exists() else []
    agent_steps = [s for s in steps if s.get("source") == "agent"]
    if [(s.get("message"), s.get("reasoning_content")) for s in agent_steps] != [
        ("", "검색하기 전에 기억으로 풀어 본다")
    ]:
        failures.append(f"추론만 하고 끊긴 호출이 ATIF 에 그대로 남지 않았다: {agent_steps}")

    # When step and call counts differ, reasoning goes on no step.
    def _reasoned(text: str) -> dict:
        reply = _completion("tool_calls", None, "q")
        reply["choices"][0]["message"]["reasoning_content"] = text
        return {"response": reply}

    def _steps(n: int) -> types.SimpleNamespace:
        return types.SimpleNamespace(
            steps=[Step(step_id=1, source="user", message="질문")]
            + [Step(step_id=i + 2, source="agent", message="") for i in range(n)]
        )

    paired = _steps(2)
    bcp._with_reasoning(paired, [_reasoned("첫째 추론"), _reasoned("둘째 추론")])
    got = [s.reasoning_content for s in paired.steps if s.source == "agent"]
    if got != ["첫째 추론", "둘째 추론"]:
        failures.append(f"여러 호출의 추론이 순서대로 제 스텝에 붙지 않았다: {got}")
    mismatched = _steps(2)
    bcp._with_reasoning(mismatched, [_reasoned("한 호출뿐")])
    got = [s.reasoning_content for s in mismatched.steps if s.source == "agent"]
    if got != [None, None]:
        failures.append(f"스텝과 호출 수가 다른데 추론을 실었다: {got}")

    # A trial cut before writing its first request leaves only tokens, without ATIF.
    unwritten = Path(tempfile.mkdtemp())
    (unwritten / bcp.CALLS_LOG).write_text(f"{first_call}\n")
    context = AgentContext()
    _agent(unwritten).populate_context_post_run(context)
    if (unwritten / spans.TRAJECTORY_FILE).exists() or context.n_input_tokens != 100:
        failures.append(f"요청 기록이 없는 trial 의 처리가 다르다: {context.n_input_tokens}")

    # A trial that never called the model leaves nothing and raises nothing.
    empty = Path(tempfile.mkdtemp())
    _agent(empty).populate_context_post_run(AgentContext())
    if (empty / spans.TRAJECTORY_FILE).exists():
        failures.append("호출 기록이 없는 trial 에 ATIF 를 썼다")


def main() -> None:
    for name, expected in OFFICIAL_SHA256.items():
        got = hashlib.sha256((bcp.OFFICIAL_DIR / name).read_bytes()).hexdigest()
        if got != expected:
            failures.append(f"들여온 공식 파일 {name} 이 공식 sha256 과 다르다: {got}")
    if sorted(OFFICIAL_SHA256) != sorted(bcp.OFFICIAL_FILES):
        failures.append(f"올리는 공식 파일과 sha 를 본 파일이 다르다: {bcp.OFFICIAL_FILES}")

    _check_agent(_check_launcher())

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: test_browsecomp_plus_agent")


if __name__ == "__main__":
    main()
