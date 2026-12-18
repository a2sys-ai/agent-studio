// Filter that records the tools and messages codex sent with each model call from the request
// TRACE lines on stderr (`codex_http_client::transport=trace`, rust-v0.162.0). Bodies hold the
// whole conversation, so those lines are dropped and never written; other lines pass through.
//
// A response's tool call ids appear only in the next request's `input`, so each line is written
// when the same thread's next request arrives; pending ones are written with `calls: []` on EOF or
// SIGTERM. Subagent threads interleave on one stderr, so requests pair by
// `client_metadata.thread_id`. Unnamed built-in tools (`{"type": "web_search"}`) are listed by
// `type`; their definitions stay as sent.
//
// Usage: codex ... 2> >(node codex.mjs <output jsonl>)

import { appendFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { inputFields, responsesMessages } from "./messages.mjs";

const [output] = process.argv.slice(2);
const TARGET = "codex_http_client::transport: ";
const POST = "POST to ";

// Requests with an unknown thread id use the key null.
const pending = new Map();
const written = new Map();
const spoken = new Map();

// `HaltOnCancel` sends TERM here too; pending requests are written before exiting.
process.on("SIGTERM", () => {
  for (const request of pending.values()) write(request, []);
  process.exit(0);
});

for await (const raw of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
  const at = raw.indexOf(TARGET);
  if (at < 0) {
    process.stdout.write(`${raw}\n`);
    continue;
  }
  const rest = raw.slice(at + TARGET.length);
  const request = rest.startsWith(POST) ? modelRequest(rest.slice(POST.length)) : null;
  if (request === null) continue;
  const previous = pending.get(request.thread);
  if (previous !== undefined) {
    write(previous, [...request.called].filter((id) => !previous.called.has(id)));
  }
  pending.set(request.thread, request);
}
for (const request of pending.values()) write(request, []);

// Null for anything but a `/responses` model call; `/responses/compact` is not a response step.
function modelRequest(rest) {
  const split = rest.indexOf(": ");
  let body;
  try {
    if (!new URL(rest.slice(0, split)).pathname.endsWith("/responses")) return null;
    body = JSON.parse(rest.slice(split + 2));
  } catch {
    return null;
  }
  // A missing key means no tools were sent; a non-array is an unknown shape and is skipped.
  const tools = body.tools === undefined ? [] : body.tools;
  if (!Array.isArray(tools)) return null;
  const input = Array.isArray(body.input) ? body.input : [];
  const called = new Set(
    input
      .filter((item) => typeof item?.call_id === "string" && !String(item.type).endsWith("_output"))
      .map((item) => item.call_id),
  );
  const thread = body.client_metadata?.thread_id;
  return {
    tools,
    called,
    thread: typeof thread === "string" ? thread : null,
    sent: responsesMessages(body),
  };
}

function write(request, calls) {
  const line = { calls, tools: request.tools.map((tool) => tool?.name ?? tool?.type) };
  const definitions = JSON.stringify(request.tools);
  if (definitions !== written.get(request.thread)) {
    line.definitions = request.tools;
    written.set(request.thread, definitions);
  }
  if (request.thread !== null) line.thread = request.thread;
  if (request.sent !== null) Object.assign(line, inputFields(spoken.get(request.thread), request.sent));
  try {
    appendFileSync(output, `${JSON.stringify(line)}\n`);
    spoken.set(request.thread, request.sent);
  } catch {}
}
