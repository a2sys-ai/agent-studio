// pi extension that records the tools and messages pi actually sent with each model call.
// Only `before_provider_request` sees the payload after filtering and other extensions, so the
// adapter loads this package after the user repo's extensions. Each line is written at the
// assistant `message_end` answering the request and carries that message's `timestamp`.
//
// prime-agent shares this extension, and its subagents write to the same file, so state is kept
// per session id. Compaction calls skip `before_provider_request` (pi 1.5.2), so
// `session_before_compact` writes the messages to summarize as a separate line keyed by
// `firstKeptEntryId`; linking by order would shift after a failed compaction.

import { appendFileSync } from "node:fs";
import { chatMessages, inputFields, piMessages } from "./messages.mjs";

// Where harbor downloads into the trial's `agent/` (harbor 0.25.0 `EnvironmentPaths.agent_dir`).
const OUTPUT = "/logs/agent/pi-request-tools.jsonl";

export default function (pi) {
  const sent = new Map();
  const written = new Map();
  const asked = new Map();
  const spoken = new Map();
  pi.on("before_provider_request", (event, ctx) => {
    // A missing key means no tools were sent; a non-array is an unknown shape and is skipped.
    const tools = event.payload?.tools;
    sent.set(session(ctx), tools === undefined ? [] : Array.isArray(tools) ? tools : null);
    try {
      asked.set(session(ctx), chatMessages(event.payload?.messages));
    } catch {
      asked.set(session(ctx), null);
    }
  });
  pi.on("session_before_compact", (event, ctx) => {
    try {
      const preparation = event.preparation ?? {};
      const messages = piMessages([
        ...(preparation.messagesToSummarize ?? []),
        ...(preparation.turnPrefixMessages ?? []),
      ]);
      if (messages === null || typeof preparation.firstKeptEntryId !== "string") return;
      const line = {
        session: session(ctx),
        compaction: preparation.firstKeptEntryId,
        input: messages,
        input_continues: false,
      };
      appendFileSync(OUTPUT, `${JSON.stringify(line)}\n`);
    } catch {}
  });
  pi.on("message_end", (event, ctx) => {
    const message = event.message;
    const id = session(ctx);
    const tools = sent.get(id) ?? null;
    if (message?.role !== "assistant" || tools === null) return;
    const line = {
      session: id,
      timestamp: message.timestamp,
      tools: tools.map((tool) => tool?.function?.name ?? tool?.name),
    };
    const definitions = JSON.stringify(tools);
    if (definitions !== written.get(id)) line.definitions = tools;
    const messages = asked.get(id) ?? null;
    if (messages !== null) Object.assign(line, inputFields(spoken.get(id), messages));
    sent.delete(id);
    asked.delete(id);
    // Definitions count as written only after the write succeeds.
    try {
      appendFileSync(OUTPUT, `${JSON.stringify(line)}\n`);
      if (line.definitions) written.set(id, definitions);
      spoken.set(id, messages);
    } catch {}
  });
}

function session(ctx) {
  return ctx?.sessionManager?.getSessionId?.();
}
