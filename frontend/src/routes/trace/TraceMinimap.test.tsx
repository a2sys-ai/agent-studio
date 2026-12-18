import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { traceModel } from '@/routes/trace/format'
import { TraceMinimap } from '@/routes/trace/TraceMinimap'
import { makeSpan } from '@/test/trace'

describe('TraceMinimap', () => {
  it('user, system 메시지 span 은 막대로 그리지 않는다', () => {
    // Spans built from ATIF user and system steps have no time window of their own (#1849).
    // Drawn, they would put bars on the tool lane that look like tool calls.
    const model = traceModel([
      makeSpan({ span_id: 't1', kind: 'turn', name: 'terminus-2', start: 0, end: 10 }),
      makeSpan({ span_id: 'sy1', kind: 'system', name: 'step 1', parent_span_id: 't1', end: 0 }),
      makeSpan({ span_id: 'u2', kind: 'user', name: 'step 2', parent_span_id: 't1', end: 0 }),
      makeSpan({ span_id: 's3', kind: 'step', name: 'step 3', parent_span_id: 't1', end: 4 }),
      makeSpan({ span_id: 'l3', kind: 'llm', name: 'gpt-5', parent_span_id: 's3', end: 4 }),
    ])
    render(<TraceMinimap model={model} selected={null} onSelect={() => {}} />)

    const bars = screen.getAllByRole('button').map((button) => button.title)
    expect(bars.filter((title) => /^(user|system) /.test(title))).toEqual([])
    expect(bars).toContainEqual(expect.stringMatching(/^llm gpt-5 · /))
  })

  it('fork 가 지점에서 쓴 메시지 행은 예전처럼 막대로 그린다', () => {
    const model = traceModel([
      makeSpan({ span_id: 't1', kind: 'turn', name: 'terminus-2', start: 0, end: 10 }),
      makeSpan({ span_id: 'l1', kind: 'llm', name: 'gpt-5', parent_span_id: 't1', end: 4 }),
      makeSpan({
        span_id: 'fork-point::message',
        kind: 'user',
        name: 'user message',
        start: 4,
        end: 4.001,
        fork_point: true,
      }),
    ])
    render(<TraceMinimap model={model} selected={null} onSelect={() => {}} />)

    const bars = screen.getAllByRole('button').map((button) => button.title)
    expect(bars).toContainEqual(expect.stringMatching(/^user message · /))
  })
})
