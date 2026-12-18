import { describe, expect, it } from 'vitest'

import { traceModel } from '@/routes/trace/format'
import {
  callParts,
  isRunning,
  turnMetrics,
  turnRows,
  turnTotals,
  unionLength,
} from '@/routes/trace/turnMetrics'
import { makeSpan, makeUsage } from '@/test/trace'

const turn = makeSpan({ span_id: 't1', kind: 'turn', name: 'turn 1', start: 0, end: 10 })

describe('unionLength', () => {
  it('겹친 구간은 한 번만 센다', () => {
    expect(
      unionLength([
        [0, 4],
        [2, 6],
        [8, 9],
      ]),
    ).toBe(7)
  })
})

describe('turnMetrics', () => {
  it('병렬 llm 호출과 겹친 tool 이 있어도 model, tool, other 의 합이 turn 시간이다', () => {
    const model = traceModel([
      turn,
      makeSpan({ span_id: 'a', parent_span_id: 't1', start: 1, end: 4, usage: makeUsage() }),
      makeSpan({ span_id: 'b', parent_span_id: 't1', start: 2, end: 5, usage: makeUsage() }),
      makeSpan({ span_id: 'c', parent_span_id: 't1', kind: 'tool', start: 4, end: 7 }),
    ])
    const row = turnMetrics(model, turn)
    expect(row.model).toBe(4)
    expect(row.tool).toBe(2)
    expect(row.other).toBe(4)
    expect(row.model + row.tool + row.other).toBe(row.duration)
    expect(row.input).toBe(662)
  })

  it('step 을 거친 호출도 그 turn 의 호출로 센다', () => {
    const model = traceModel([
      turn,
      makeSpan({ span_id: 's', parent_span_id: 't1', kind: 'step', start: 0, end: 10 }),
      makeSpan({ span_id: 'a', parent_span_id: 's', start: 1, end: 3 }),
    ])
    expect(turnMetrics(model, turn).llmCount).toBe(1)
  })

  it('비용 기록이 없는 호출이 있으면 표시하고, 하나도 없으면 비용은 null 이다', () => {
    const model = traceModel([
      turn,
      makeSpan({ span_id: 'a', parent_span_id: 't1', usage: makeUsage({ cost_usd: 0.5 }) }),
      makeSpan({ span_id: 'b', parent_span_id: 't1', usage: makeUsage({ cost_usd: null }) }),
    ])
    const row = turnMetrics(model, turn)
    expect(row.cost).toBe(0.5)
    expect(row.costMissing).toBe(true)
    expect(turnTotals([row]).costMissing).toBe(1)

    const none = traceModel([turn, makeSpan({ span_id: 'c', parent_span_id: 't1', usage: null })])
    expect(turnMetrics(none, turn).cost).toBeNull()
  })

  it('turn span 이 usage 를 실으면 토큰과 비용은 그 값이고, 아래 llm 의 usage 는 더하지 않는다', () => {
    // A trace that puts step metrics on the turn and leaves llm usage empty, like Workflows and
    // Agents.
    const metered = {
      ...turn,
      usage: makeUsage({
        input_tokens: 1200,
        cached_tokens: 900,
        output_tokens: 80,
        cost_usd: 0.02,
      }),
    }
    const model = traceModel([
      metered,
      makeSpan({ span_id: 'a', parent_span_id: 't1', start: 1, end: 4, usage: null }),
    ])
    const row = turnMetrics(model, metered)
    expect(row.input).toBe(1200)
    expect(row.cached).toBe(900)
    expect(row.output).toBe(80)
    expect(row.cost).toBe(0.02)
    expect(row.costMissing).toBe(false)
    expect(row.model).toBe(3)

    // Either way, llm usage is not added on top.
    const both = traceModel([
      metered,
      makeSpan({ span_id: 'a', parent_span_id: 't1', usage: makeUsage({ cost_usd: 0.5 }) }),
    ])
    expect(turnMetrics(both, metered).cost).toBe(0.02)

    const unpriced = { ...turn, usage: makeUsage({ cost_usd: null }) }
    const noCost = turnMetrics(traceModel([unpriced]), unpriced)
    expect(noCost.cost).toBeNull()
    expect(noCost.costMissing).toBe(true)
  })

  it('호출이 없는 turn 은 시간 전부가 other 다', () => {
    const rows = turnRows(traceModel([turn]))
    expect(rows).toHaveLength(1)
    expect(rows[0].other).toBe(10)
    expect(rows[0].calls).toHaveLength(0)
  })

  it('도는 trace 에서 소요 시간이 없는 호출만 진행 중이고, 끝난 호출은 ok 가 null 이어도 model 몫이다', () => {
    const settled = makeSpan({ span_id: 'a', parent_span_id: 't1', start: 1, end: 3, ok: null })
    const pending = makeSpan({ span_id: 'b', parent_span_id: 't1', start: 5, end: 5, ok: null })
    const model = traceModel([turn, settled, pending])
    expect(isRunning(settled, true)).toBe(false)
    expect(isRunning(pending, true)).toBe(true)
    expect(isRunning(pending, false)).toBe(false)
    expect(turnMetrics(model, turn).model).toBe(2)
  })
})

describe('callParts', () => {
  it('서빙 값이 없으면 나누지 않는다', () => {
    expect(callParts(makeSpan({ span_id: 'a', start: 0, end: 2 }))).toEqual({ model: 2 })
  })

  it('서빙 값이 있으면 queue, prefill, decode 와 나머지로 나눈다', () => {
    const node = makeSpan({
      span_id: 'a',
      start: 0,
      end: 2,
      serving: { queued: 0.1, prefill: 0.4, decode: 1.2, first_token: 0.5, total: 1.7 },
    })
    const parts = callParts(node)
    expect(parts.queue).toBe(0.1)
    expect(parts.decode).toBe(1.2)
    expect(parts.rest).toBeCloseTo(0.3)
    expect(parts.model).toBeUndefined()
  })
})
