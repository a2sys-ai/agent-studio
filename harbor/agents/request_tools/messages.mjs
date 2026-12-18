// Converts the request messages of a model call to the OpenAI chat shape the Trace screen reads.
// Mirrored in `studio/fork/harnesses/request_messages.py` (`test_request_messages.py`).
// Converters return null rather than a partial conversation when any item cannot be converted.

// [the rest, true] if the previous call's messages are the front of this call's, else [all, false].
export function newMessages(previous, current) {
  if (
    Array.isArray(previous) &&
    previous.length > 0 &&
    previous.length <= current.length &&
    previous.every((message, index) => same(message, current[index]))
  ) {
    return [current.slice(previous.length), true];
  }
  return [current, false];
}

// Writers must take a call's messages as the previous only after actually writing its line.
export function inputFields(previous, current) {
  const [input, continues] = newMessages(previous, current);
  return { input, input_continues: continues };
}

// Messages of an OpenAI chat completions request, or null if any cannot be shaped.
export function chatMessages(messages) {
  if (!Array.isArray(messages)) return null;
  const shaped = messages.map(chatMessage);
  return shaped.includes(null) ? null : shaped;
}

export function chatMessage(message) {
  if (!isObject(message) || typeof message.role !== "string") return null;
  const shaped = { role: message.role };
  if (message.content !== undefined && message.content !== null) shaped.content = textContent(message.content);
  const reasoning = message.reasoning_content ?? message.reasoning;
  if (typeof reasoning === "string" && reasoning) shaped.reasoning = reasoning;
  const calls = (Array.isArray(message.tool_calls) ? message.tool_calls : [])
    .map(chatToolCall)
    .filter((call) => call !== null);
  if (calls.length > 0) shaped.tool_calls = calls;
  if (typeof message.tool_call_id === "string") shaped.tool_call_id = message.tool_call_id;
  return shaped;
}

// Anthropic Messages API request (`system`, `messages`); `redacted_thinking` is skipped.
export function anthropicMessages(body) {
  if (!isObject(body) || !Array.isArray(body.messages)) return null;
  const shaped = [];
  const system = blocksText(body.system);
  if (system === null) return null;
  if (system !== "") shaped.push({ role: "system", content: system });
  for (const message of body.messages) {
    const converted = anthropicMessage(message);
    if (converted === null) return null;
    shaped.push(...converted);
  }
  return shaped;
}

function anthropicMessage(message) {
  if (!isObject(message) || typeof message.role !== "string") return null;
  const blocks = typeof message.content === "string"
    ? [{ type: "text", text: message.content }]
    : message.content;
  if (!Array.isArray(blocks)) return null;
  const results = [];
  const texts = [];
  const others = [];
  const calls = [];
  let reasoning = "";
  for (const block of blocks) {
    if (!isObject(block)) return null;
    if (block.type === "text") texts.push(String(block.text ?? ""));
    else if (block.type === "thinking") reasoning += String(block.thinking ?? "");
    else if (block.type === "redacted_thinking") continue;
    else if (block.type === "tool_use") {
      calls.push({
        id: block.id,
        function: { name: block.name, arguments: JSON.stringify(block.input ?? {}) },
      });
    } else if (block.type === "tool_result") {
      const content = blocksText(block.content);
      results.push({
        role: "tool",
        tool_call_id: block.tool_use_id,
        content: content === null ? unmarked(block.content) : content,
      });
    } else others.push(unmarked(block));
  }
  const shaped = { role: message.role };
  if (others.length > 0) shaped.content = [...texts.map((text) => ({ type: "text", text })), ...others];
  else if (texts.length > 0) shaped.content = texts.join("\n\n");
  if (reasoning) shaped.reasoning = reasoning;
  if (calls.length > 0) shaped.tool_calls = calls;
  const kept = "content" in shaped || "reasoning" in shaped || "tool_calls" in shaped;
  return [...results, ...(kept ? [shaped] : [])];
}

// OpenAI Responses API request (`instructions`, `input`). Each item becomes one message.
export function responsesMessages(body) {
  if (!isObject(body)) return null;
  const items = typeof body.input === "string" ? [{ type: "message", role: "user", content: body.input }] : body.input;
  if (!Array.isArray(items)) return null;
  const shaped = [];
  if (typeof body.instructions === "string" && body.instructions) {
    shaped.push({ role: "system", content: body.instructions });
  }
  for (const item of items) {
    const converted = responsesItem(item);
    if (converted === null) return null;
    shaped.push(converted);
  }
  return shaped;
}

function responsesItem(item) {
  if (!isObject(item)) return null;
  const type = item.type ?? (typeof item.role === "string" ? "message" : undefined);
  if (type === "message") {
    if (typeof item.role !== "string") return null;
    const text = typeof item.content === "string" ? item.content : partsText(item.content);
    return text === null ? { role: item.role, content: unmarked(item.content) } : { role: item.role, content: text };
  }
  if (type === "function_call" || type === "custom_tool_call") {
    const args = type === "function_call" ? item.arguments : item.input;
    return {
      role: "assistant",
      tool_calls: [{ id: item.call_id, function: { name: item.name, arguments: asText(args) } }],
    };
  }
  if (type === "local_shell_call") {
    return {
      role: "assistant",
      tool_calls: [{ id: item.call_id, function: { name: "local_shell", arguments: asText(item.action) } }],
    };
  }
  if (type === "function_call_output" || type === "custom_tool_call_output") {
    const output = typeof item.output === "string" ? item.output : partsText(item.output);
    return { role: "tool", tool_call_id: item.call_id, content: output ?? unmarked(item.output) };
  }
  if (type === "reasoning") {
    // codex 0.158.0 fills only `content`'s `reasoning_text`. Ciphertext-only items drop the
    // ciphertext, as with Anthropic's `redacted_thinking`.
    const reasoning = partsText(item.summary) || partsText(item.content) || "";
    if (reasoning) return { role: "assistant", reasoning };
    const { encrypted_content: _, ...readable } = item;
    return { role: type, content: unmarked(readable) };
  }
  if (typeof type !== "string") return null;
  return { role: type, content: unmarked(item) };
}

// OpenTelemetry GenAI `gen_ai.input.messages` and `gen_ai.system_instructions`.
export function genaiMessages(messages, instructions) {
  if (!Array.isArray(messages)) return null;
  const shaped = [];
  if (instructions !== undefined) {
    const system = Array.isArray(instructions) ? partsText(instructions, "content") : instructions;
    if (typeof system !== "string") return null;
    if (system) shaped.push({ role: "system", content: system });
  }
  for (const message of messages) {
    if (!isObject(message) || typeof message.role !== "string" || !Array.isArray(message.parts)) return null;
    const texts = [];
    const others = [];
    const calls = [];
    const results = [];
    let reasoning = "";
    for (const part of message.parts) {
      if (!isObject(part)) return null;
      if (part.type === "text") texts.push(String(part.content ?? ""));
      else if (part.type === "reasoning") reasoning += String(part.content ?? "");
      else if (part.type === "tool_call") {
        calls.push({ id: part.id, function: { name: part.name, arguments: asText(part.arguments) } });
      } else if (part.type === "tool_call_response") {
        results.push({ role: "tool", tool_call_id: part.id, content: asText(part.response ?? part.result) });
      } else others.push(part);
    }
    const one = { role: message.role };
    if (others.length > 0) one.content = [...texts.map((text) => ({ type: "text", content: text })), ...others];
    else if (texts.length > 0) one.content = texts.join("\n\n");
    if (reasoning) one.reasoning = reasoning;
    if (calls.length > 0) one.tool_calls = calls;
    shaped.push(...results);
    if ("content" in one || "reasoning" in one || "tool_calls" in one) shaped.push(one);
  }
  return shaped;
}

// pi `AgentMessage`s, the shape compaction summarizes (pi 1.5.2 `session_before_compact`).
export function piMessages(messages) {
  if (!Array.isArray(messages)) return null;
  const shaped = [];
  for (const message of messages) {
    if (!isObject(message) || typeof message.role !== "string") return null;
    if (message.role === "toolResult") {
      const content = typeof message.content === "string" ? message.content : partsText(message.content);
      shaped.push({ role: "tool", tool_call_id: message.toolCallId, content: content ?? message.content });
      continue;
    }
    if (message.role !== "user" && message.role !== "assistant") {
      const text = message.content ?? message.summary ?? message.output;
      shaped.push({ role: message.role, content: text === undefined ? message : text });
      continue;
    }
    const blocks = typeof message.content === "string" ? [{ type: "text", text: message.content }] : message.content;
    if (!Array.isArray(blocks)) return null;
    const texts = [];
    const others = [];
    const calls = [];
    let reasoning = "";
    for (const block of blocks) {
      if (!isObject(block)) return null;
      if (block.type === "text") texts.push(String(block.text ?? ""));
      else if (block.type === "thinking") reasoning += String(block.thinking ?? "");
      else if (block.type === "toolCall") {
        calls.push({ id: block.id, function: { name: block.name, arguments: asText(block.arguments) } });
      } else others.push(block);
    }
    const one = { role: message.role };
    if (others.length > 0) one.content = [...texts.map((text) => ({ type: "text", text })), ...others];
    else if (texts.length > 0) one.content = texts.join("\n\n");
    if (reasoning) one.reasoning = reasoning;
    if (calls.length > 0) one.tool_calls = calls;
    shaped.push(one);
  }
  return shaped;
}

// pi, prime-agent and openhands send even a single text as an array of `text` parts.
function textContent(content) {
  if (
    Array.isArray(content) &&
    content.length > 0 &&
    content.every((part) => isObject(part) && part.type === "text" && typeof part.text === "string")
  ) {
    return content.map((part) => part.text).join("\n\n");
  }
  return content;
}

function chatToolCall(call) {
  if (!isObject(call) || !isObject(call.function) || typeof call.function.name !== "string") return null;
  const shaped = { function: { name: call.function.name, arguments: asText(call.function.arguments) } };
  if (typeof call.id === "string") shaped.id = call.id;
  return shaped;
}

function blocksText(value) {
  if (value === undefined || value === null) return "";
  if (typeof value === "string") return value;
  if (!Array.isArray(value)) return null;
  if (!value.every((block) => isObject(block) && block.type === "text")) return null;
  return value.map((block) => String(block.text ?? "")).join("\n\n");
}

function partsText(parts, field = "text") {
  if (!Array.isArray(parts)) return null;
  const texts = [];
  for (const part of parts) {
    if (!isObject(part) || typeof part[field] !== "string") return null;
    texts.push(part[field]);
  }
  return texts.join("\n\n");
}

function asText(value) {
  return typeof value === "string" ? value : JSON.stringify(value ?? null);
}

// Markers like `cache_control` move between calls and would break the continuation check.
function unmarked(value) {
  if (Array.isArray(value)) return value.map(unmarked);
  if (!isObject(value)) return value;
  const copy = {};
  for (const [key, inner] of Object.entries(value)) {
    if (key !== "cache_control") copy[key] = unmarked(inner);
  }
  return copy;
}

function same(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
