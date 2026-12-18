import type { SpanNode, SpanTrace } from '@/api/queries/runs'

/** One span. The screen reads twelve fields, so tests do not rewrite them each time. */
export function makeSpan(overrides: Partial<SpanNode> & { span_id: string }): SpanNode {
  return {
    parent_span_id: null,
    kind: 'llm',
    name: 'moonshotai/kimi-k2',
    start: 0,
    end: 1,
    ok: true,
    error: null,
    input: null,
    output: null,
    input_chars: null,
    output_chars: null,
    input_truncated: false,
    output_truncated: false,
    usage: null,
    tool_call_id: null,
    fork_point: false,
    ...overrides,
  }
}

export function makeUsage(overrides: Partial<NonNullable<SpanNode['usage']>> = {}) {
  return {
    input_tokens: 331,
    output_tokens: 42,
    cached_tokens: 0,
    cache_write_tokens: 0,
    reasoning_tokens: null,
    cost_usd: 0.000861,
    prompt_cost_usd: 0.000742,
    completion_cost_usd: 0.000119,
    ...overrides,
  }
}

const SYSTEM = { role: 'system', content: 'You are a coding agent.' }
const USER = { role: 'user', content: 'probe.txt 에 12 바이트를 쓴다.' }
const ASSISTANT = {
  role: 'assistant',
  reasoning: '파일을 먼저 만든다.',
  content: '',
  tool_calls: [
    { id: 'call_1', function: { name: 'write_file', arguments: '{"path": "probe.txt"}' } },
  ],
}
const TOOL_RESULT = { role: 'tool', tool_call_id: 'call_1', content: 'wrote 12 bytes' }
// Calls of the second turn, as they come when the provider numbers ids continuously.
const ASSISTANT_2 = {
  ...ASSISTANT,
  tool_calls: [
    { id: 'call_2', function: { name: 'write_file', arguments: '{"path": "probe.txt"}' } },
  ],
}

// Same makeup as a real trace: 2 turns, 4 llm, 2 tool. Epoch seconds are used as is, so the tests
// also check that the screen converts them to relative time.
const T0 = 1786363466.52

export const TRACE_NODES: SpanNode[] = [
  makeSpan({
    span_id: 'turn0001',
    kind: 'turn',
    name: 'coding-agent',
    start: T0,
    end: T0 + 5.919,
    input: 'probe.txt 에 12 바이트를 쓴다.',
    output: 'wrote 12 bytes',
  }),
  makeSpan({
    span_id: 'llm00001',
    parent_span_id: 'turn0001',
    start: T0 + 0.001,
    end: T0 + 4.693,
    input: [SYSTEM, USER],
    output: ASSISTANT,
    usage: makeUsage(),
  }),
  makeSpan({
    span_id: 'tool0001',
    parent_span_id: 'turn0001',
    kind: 'tool',
    name: 'write_file',
    start: T0 + 4.7,
    end: T0 + 4.701,
    input: '{"path": "probe.txt"}',
    output: 'wrote 12 bytes',
    tool_call_id: 'call_1',
  }),
  makeSpan({
    span_id: 'llm00002',
    parent_span_id: 'turn0001',
    start: T0 + 4.71,
    end: T0 + 5.918,
    input: [SYSTEM, USER, ASSISTANT, TOOL_RESULT],
    output: { role: 'assistant', content: 'wrote 12 bytes' },
    usage: makeUsage({ input_tokens: 921, cached_tokens: 256 }),
  }),
  makeSpan({
    span_id: 'turn0002',
    kind: 'turn',
    name: 'coding-agent',
    start: T0 + 6.3,
    end: T0 + 13.568,
    input: '한 번 더 확인한다.',
    output: 'ok',
  }),
  makeSpan({
    span_id: 'llm00003',
    parent_span_id: 'turn0002',
    start: T0 + 6.31,
    end: T0 + 9.0,
    input: [SYSTEM, USER, ASSISTANT, TOOL_RESULT],
    output: ASSISTANT_2,
    usage: makeUsage(),
  }),
  // The same tool called again with the same arguments; the index should light a warn dot here.
  makeSpan({
    span_id: 'tool0002',
    parent_span_id: 'turn0002',
    kind: 'tool',
    name: 'write_file',
    start: T0 + 9.1,
    end: T0 + 9.101,
    input: '{"path": "probe.txt"}',
    output: 'wrote 12 bytes',
    tool_call_id: 'call_2',
  }),
  makeSpan({
    span_id: 'llm00004',
    parent_span_id: 'turn0002',
    start: T0 + 9.2,
    end: T0 + 13.568,
    input: [SYSTEM, USER, ASSISTANT, TOOL_RESULT],
    output: { role: 'assistant', content: 'ok' },
    usage: makeUsage({ reasoning_tokens: 64 }),
  }),
]

export const TRACE: SpanTrace = {
  trace_id: '2540f577aa6340c48b44385b432d728b',
  nodes: TRACE_NODES,
}

// A trace with steps. The agent SDK groups each loop pass within a turn as a step, giving four
// levels. Steps carry neither body nor usage; their child llm and tool spans hold them.
export const STEP_TRACE_NODES: SpanNode[] = [
  makeSpan({
    span_id: 'turn0001',
    kind: 'turn',
    name: 'coding-agent',
    start: T0,
    end: T0 + 9.0,
    input: 'probe.txt 에 12 바이트를 쓴다.',
    output: 'wrote 12 bytes',
  }),
  makeSpan({
    span_id: 'step0001',
    parent_span_id: 'turn0001',
    kind: 'step',
    name: 'step 1',
    start: T0 + 0.005,
    end: T0 + 4.71,
  }),
  makeSpan({
    span_id: 'llm00001',
    parent_span_id: 'step0001',
    start: T0 + 0.01,
    end: T0 + 4.69,
    input: [SYSTEM, USER],
    output: ASSISTANT,
    usage: makeUsage(),
  }),
  makeSpan({
    span_id: 'tool0001',
    parent_span_id: 'step0001',
    kind: 'tool',
    name: 'write_file',
    start: T0 + 4.7,
    end: T0 + 4.705,
    input: '{"path": "probe.txt"}',
    output: 'wrote 12 bytes',
    tool_call_id: 'call_1',
  }),
  makeSpan({
    span_id: 'step0002',
    parent_span_id: 'turn0001',
    kind: 'step',
    name: 'step 2',
    start: T0 + 4.72,
    end: T0 + 9.0,
  }),
  makeSpan({
    span_id: 'llm00002',
    parent_span_id: 'step0002',
    start: T0 + 4.73,
    end: T0 + 8.9,
    input: [SYSTEM, USER, ASSISTANT, TOOL_RESULT],
    output: { role: 'assistant', content: 'wrote 12 bytes' },
    usage: makeUsage({ input_tokens: 921, cached_tokens: 256 }),
  }),
]

export const STEP_TRACE: SpanTrace = {
  trace_id: '7b1e0d4c9f2a4d3b8e6c5a4f3d2b1a09',
  nodes: STEP_TRACE_NODES,
}
