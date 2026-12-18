// OTLP/HTTP receiver that records the tools and messages openclaw sent with each model call.
// openclaw exports them only as `openclaw.model.call` span attrs with
// `diagnostics.otel.captureContent` (v2026.10.9). Lines have the same shape as `claude_code.mjs`,
// but truncated attrs leave out `tools` or `input`, and such a call still gets a line with `calls`.
//
// Usage: node openclaw.mjs <port> <output jsonl>

import { appendFileSync } from "node:fs";
import { createServer } from "node:http";
import { gunzipSync } from "node:zlib";
import { genaiMessages, inputFields } from "./messages.mjs";

const [port, output] = process.argv.slice(2);
const MODEL_CALL = "openclaw.model.call";

let written = null;
let spoken = null;

createServer((req, res) => {
  const chunks = [];
  req.on("data", (chunk) => chunks.push(chunk));
  req.on("end", () => {
    try {
      let body = Buffer.concat(chunks);
      if (req.headers["content-encoding"] === "gzip") body = gunzipSync(body);
      if (req.url === "/v1/traces") record(body);
    } catch {}
    res.writeHead(200, { "Content-Type": "application/x-protobuf" });
    res.end();
  });
}).listen(Number(port), "127.0.0.1");

function record(body) {
  const spans = [];
  for (const resourceSpans of messages(body, 1)) {
    for (const scopeSpans of messages(resourceSpans, 2)) {
      for (const span of messages(scopeSpans, 2)) {
        const name = strings(span, 5)[0];
        if (name === MODEL_CALL) spans.push({ start: fixed64(span, 7), attrs: attributes(span) });
      }
    }
  }
  spans.sort((a, b) => (a.start < b.start ? -1 : a.start > b.start ? 1 : 0));
  for (const { attrs } of spans) {
    const line = { calls: toolCallIds(attrs["gen_ai.output.messages"]) };
    const tools = sentTools(attrs);
    if (tools !== null) {
      line.tools = tools.map((tool) => tool?.name);
      const definitions = JSON.stringify(tools);
      if (definitions !== written) {
        line.definitions = tools;
        written = definitions;
      }
    }
    const sent = sentMessages(attrs);
    if (sent !== null) Object.assign(line, inputFields(spoken, sent));
    appendFileSync(output, `${JSON.stringify(line)}\n`);
    spoken = sent;
  }
}

function sentMessages(attrs) {
  const messages = parsed(attrs["gen_ai.input.messages"]);
  if (messages === null) return null;
  const raw = attrs["gen_ai.system_instructions"];
  const instructions = raw === undefined ? undefined : parsed(raw);
  if (instructions === null) return null;
  return genaiMessages(messages, instructions);
}

function parsed(raw) {
  if (typeof raw !== "string") return null;
  try {
    const value = JSON.parse(raw);
    return truncated(value) ? null : value;
  } catch {
    return null;
  }
}

// The plugin truncates attr JSON over 131072 characters, so truncated values are not what was sent.
function sentTools(attrs) {
  const raw = attrs["gen_ai.tool.definitions"];
  if (raw === undefined) return attrs["openclaw.model_call.prompt.tool_definitions_count"] === 0 ? [] : null;
  let tools;
  try {
    tools = JSON.parse(raw);
  } catch {
    return null;
  }
  return Array.isArray(tools) && !truncated(tools) ? tools : null;
}

// Objects with only `truncated` may be schema values, so another marker key is required.
function truncated(value) {
  if (typeof value === "string") return value.endsWith("...(truncated)");
  if (Array.isArray(value)) return value.some(truncated);
  if (value !== null && typeof value === "object") {
    const marked =
      value.truncated === true &&
      ("reason" in value || "omittedItems" in value || "omittedFields" in value);
    return marked || Object.values(value).some(truncated);
  }
  return false;
}

// Truncated JSON still has each `id` before the long `arguments` (seen in 2026.10.9).
function toolCallIds(raw) {
  let messages;
  try {
    messages = JSON.parse(raw ?? "[]");
  } catch {
    return [...String(raw).matchAll(/"type":"tool_call","name":"[^"]*","id":"([^"]+)"/g)].map(
      (match) => match[1],
    );
  }
  return (Array.isArray(messages) ? messages : [])
    .flatMap((message) => (Array.isArray(message?.parts) ? message.parts : []))
    .filter((part) => part?.type === "tool_call" && typeof part.id === "string")
    .map((part) => part.id);
}

// String (`AnyValue` field 1) and integer (field 3) attrs (`KeyValue` field 9).
function attributes(span) {
  const attrs = {};
  for (const keyValue of messages(span, 9)) {
    const key = strings(keyValue, 1)[0];
    const value = messages(keyValue, 2)[0];
    if (key === undefined || value === undefined) continue;
    for (const [field, , data] of fields(value)) {
      if (field === 1) attrs[key] = data.toString("utf8");
      if (field === 3) attrs[key] = Number(data);
    }
  }
  return attrs;
}

function* fields(buffer) {
  let at = 0;
  while (at < buffer.length) {
    const [tag, afterTag] = varint(buffer, at);
    const field = Number(tag >> 3n);
    const wire = Number(tag & 7n);
    if (wire === 0) {
      const [value, next] = varint(buffer, afterTag);
      yield [field, wire, value];
      at = next;
    } else if (wire === 1) {
      yield [field, wire, buffer.readBigUInt64LE(afterTag)];
      at = afterTag + 8;
    } else if (wire === 2) {
      const [length, start] = varint(buffer, afterTag);
      const end = start + Number(length);
      yield [field, wire, buffer.subarray(start, end)];
      at = end;
    } else if (wire === 5) {
      at = afterTag + 4;
    } else {
      return;
    }
  }
}

function varint(buffer, at) {
  let value = 0n;
  let shift = 0n;
  for (;;) {
    const byte = buffer[at++];
    if (byte === undefined) throw new RangeError("varint 가 끝나기 전에 body 가 끝났다");
    value |= BigInt(byte & 0x7f) << shift;
    if (byte < 0x80) return [value, at];
    shift += 7n;
  }
}

function messages(buffer, number) {
  return [...fields(buffer)].filter(([field, wire]) => field === number && wire === 2).map(([, , data]) => data);
}

function strings(buffer, number) {
  return messages(buffer, number).map((data) => data.toString("utf8"));
}

function fixed64(buffer, number) {
  const found = [...fields(buffer)].find(([field, wire]) => field === number && wire === 1);
  return found ? found[2] : 0n;
}
