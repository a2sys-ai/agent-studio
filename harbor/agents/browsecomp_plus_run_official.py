"""Run the BrowseComp-Plus official agent (`glm_zai_client.main`) in the task container.

Called as `python3 <this file> <question file> <model id> [official arguments...]`; everything not
passed uses the official defaults. The official files are not modified; three things change
outside them.

- Model address: `openai.OpenAI` is replaced with a subclass using `OPENAI_API_KEY` and
  `OPENAI_BASE_URL` instead of the hard-coded Z.ai URL. Request bodies are unchanged.
- Model call record: each call appends the response to CALLS_LOG with only the new messages
  (`input_continues`, as `request_messages.new_messages`), then rewrites REQUEST_PATH whole.
- Search record: the searcher is wrapped to log queries and docids to SEARCH_LOG as
  `browsecomp-plus-mcp` does, including failed calls, so grading counts recall as usual.

The response file is written only under the condition the official `evaluate_run.py` accepts.
Uses only the task image's Python (3.10) and the official dependencies.
"""

import glob
import json
import os
import sys
import time

OFFICIAL_ROOT = "/opt/browsecomp-plus"
SEARCH_AGENT_DIR = os.path.join(OFFICIAL_ROOT, "search_agent")
INDEX_PATH = os.path.join(OFFICIAL_ROOT, "indexes", "bm25")

LOG_DIR = "/logs/agent"
RUN_DIR = os.path.join(LOG_DIR, "browsecomp-plus-run")
CALLS_LOG = os.path.join(LOG_DIR, "browsecomp-plus-calls.jsonl")
REQUEST_PATH = os.path.join(LOG_DIR, "browsecomp-plus-request.json")
SEARCH_LOG = os.path.join(LOG_DIR, "browsecomp-plus-searches.jsonl")
RESPONSE_PATH = "/app/response.txt"

calls_logged = 0
sent_before = None


def _append(path, record):
    with open(path, "a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")


class LoggedSearcher:
    """Call the official searcher as is and only log calls, like `browsecomp-plus-mcp` does."""

    def __init__(self, searcher):
        self._searcher = searcher

    def __getattr__(self, name):
        return getattr(self._searcher, name)

    def search(self, query, k=10):
        docids = []
        try:
            hits = self._searcher.search(query, k)
            docids = [hit["docid"] for hit in hits]
            return hits
        finally:
            _append(SEARCH_LOG, {"query": query, "docids": docids})


def _new_messages(previous, current):
    """(the rest, True) when the previous call's messages prefix this call's, else (all, False)."""
    if previous and len(previous) <= len(current) and current[: len(previous)] == previous:
        return current[len(previous) :], True
    return current, False


def _gateway_client(openai_module):
    """An `OpenAI` that swaps in Studio's URL and key and records calls."""
    gateway_base_url = os.environ["OPENAI_BASE_URL"]

    class GatewayOpenAI(openai_module.OpenAI):
        def __init__(self, *, api_key, base_url=None, **kwargs):
            super().__init__(api_key=api_key, base_url=gateway_base_url, **kwargs)
            completions = self.chat.completions
            create = completions.create

            def recorded(**request):
                global calls_logged, sent_before
                started = time.time()
                response = create(**request)
                tools = request.get("tools") or []
                # Copied so later changes by the official loop do not alter the record.
                messages = json.loads(json.dumps(request["messages"]))
                sent, continues = _new_messages(sent_before, messages)
                sent_before = messages
                _append(
                    CALLS_LOG,
                    {
                        "tools": [tool["function"]["name"] for tool in tools],
                        "response": response.model_dump(),
                        "window": [started, time.time()],
                        "input": sent,
                        "input_continues": continues,
                    },
                )
                calls_logged += 1
                partial = REQUEST_PATH + ".partial"
                with open(partial, "w", encoding="utf-8") as sent:
                    json.dump(
                        {"calls": calls_logged, "messages": request["messages"], "tools": tools},
                        sent,
                    )
                os.replace(partial, REQUEST_PATH)
                return response

            completions.create = recorded

    return GatewayOpenAI


def _write_response():
    """Write the last text to the response file when the official run finished with `stop`."""
    records = glob.glob(os.path.join(RUN_DIR, "run_*.json"))
    if len(records) != 1:
        raise RuntimeError(f"expected one official run record in {RUN_DIR}, found {len(records)}")
    with open(records[0], encoding="utf-8") as record:
        run = json.load(record)
    results = run["result"]
    if run["status"] == "completed" and results and results[-1]["type"] == "output_text":
        with open(RESPONSE_PATH, "w", encoding="utf-8") as response:
            response.write(results[-1]["output"])


def main(question_path, model, options=()):
    with open(question_path, encoding="utf-8") as question:
        query = question.read()
    os.environ["ZAI_API_KEY"] = os.environ["OPENAI_API_KEY"]

    import openai

    openai.OpenAI = _gateway_client(openai)
    sys.path.insert(0, SEARCH_AGENT_DIR)
    import glm_zai_client

    handler_init = glm_zai_client.SearchToolHandler.__init__

    def init(self, searcher, *args, **kwargs):
        handler_init(self, LoggedSearcher(searcher), *args, **kwargs)

    glm_zai_client.SearchToolHandler.__init__ = init

    os.makedirs(LOG_DIR, exist_ok=True)
    sys.argv = [
        "glm_zai_client.py",
        "--query",
        query,
        "--model",
        model,
        "--output-dir",
        RUN_DIR,
        "--searcher-type",
        "bm25",
        "--index-path",
        INDEX_PATH,
        *options,
    ]
    glm_zai_client.main()
    _write_response()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
