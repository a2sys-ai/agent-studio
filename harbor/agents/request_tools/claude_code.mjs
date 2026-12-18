// Records the tools and messages claude-code sent with each model call, from the request bodies
// `OTEL_LOG_RAW_API_BODIES=file:<dir>` writes (seen in 2.1.316), then deletes the bodies.
// Bodies hold the whole conversation, so the adapter keeps that directory out of trial artifacts.
// Files are read in `index.jsonl` order, which lists only calls that got a response, not retries.
// Each line has `calls` (tool call ids of the response), `tools`, `definitions` (only when they
// change) and `input` (`inputFields` in `messages.mjs`).
//
// Usage: node claude_code.mjs <body directory> <output jsonl>

import { appendFileSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { anthropicMessages, inputFields } from "./messages.mjs";

const [bodies, output] = process.argv.slice(2);

try {
  let written = null;
  let spoken = null;
  for (const entry of jsonLines(join(bodies, "index.jsonl"))) {
    const request = readJson(join(bodies, String(entry.request_file)));
    if (request === null) continue;
    // A missing key means no tools were sent; a non-array is an unknown shape and is skipped.
    const tools = request.tools === undefined ? [] : request.tools;
    if (!Array.isArray(tools)) continue;
    const response = readJson(join(bodies, String(entry.response_file)));
    const content = Array.isArray(response?.content) ? response.content : [];
    const line = {
      calls: content.filter((block) => block?.type === "tool_use").map((block) => block.id),
      tools: tools.map((tool) => tool?.name),
    };
    const definitions = JSON.stringify(tools);
    if (definitions !== written) {
      line.definitions = tools;
      written = definitions;
    }
    const sent = anthropicMessages(request);
    if (sent !== null) Object.assign(line, inputFields(spoken, sent));
    appendFileSync(output, `${JSON.stringify(line)}\n`);
    spoken = sent;
  }
} finally {
  rmSync(bodies, { recursive: true, force: true });
}

function jsonLines(path) {
  let text;
  try {
    text = readFileSync(path, "utf8");
  } catch {
    return [];
  }
  return text.split("\n").flatMap((raw) => {
    try {
      return raw.trim() ? [JSON.parse(raw)] : [];
    } catch {
      return [];
    }
  });
}

// The last response may be left as an empty file (seen in 2.1.316).
function readJson(path) {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return null;
  }
}
