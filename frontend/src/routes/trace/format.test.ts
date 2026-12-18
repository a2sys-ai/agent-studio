import { describe, expect, it } from 'vitest'

import { ACCURACY, REVIEWBENCH } from '@/test/scoring'
import {
  axisMarks,
  kindColor,
  barClass,
  failedAncestry,
  failedCount,
  isInherited,
  outcomeOf,
  pairedCall,
  placeInherited,
  replyMessageOf,
  seconds,
  sectionsOf,
  tickLabel,
  toolCallIds,
  traceModel,
  visibleRows,
} from '@/routes/trace/format'
import { makeSpan, STEP_TRACE_NODES, TRACE_NODES } from '@/test/trace'

describe('seconds', () => {
  it('0.038초부터 1,412초까지 한 표기로 담지 않는다', () => {
    expect(seconds(0.038)).toBe('38ms')
    expect(seconds(4.692)).toBe('4.69s')
    expect(seconds(167.9)).toBe('2m 48s')
  })
})

describe('tickLabel', () => {
  it('축 라벨은 소요 표기보다 짧다 — 눈금 여덟 개가 한 줄에 들어가야 한다', () => {
    expect(tickLabel(0)).toBe('0')
    expect(tickLabel(0.25)).toBe('250ms')
    expect(tickLabel(4.68)).toBe('4.7s')
    expect(tickLabel(120)).toBe('2m')
    expect(tickLabel(168)).toBe('2m48s')
  })
})

describe('axisMarks', () => {
  it('눈금 수를 폭에서 정한다 — 좁히면 라벨이 겹치지 않게 줄어든다', () => {
    const wide = axisMarks(13.568, 700)
    const narrow = axisMarks(13.568, 180)

    expect(narrow.length).toBeLessThan(wide.length)
    expect(wide[1] - wide[0]).toBeLessThan(narrow[1] - narrow[0])
  })

  it('마지막 눈금은 언제나 전체 길이다', () => {
    expect(axisMarks(13.568, 700).at(-1)).toBe(13.568)
    expect(axisMarks(13.568, 120).at(-1)).toBe(13.568)
  })

  it('총량 라벨이 직전 라벨과 포개질 폭이면 직전 눈금을 총량으로 바꾼다', () => {
    // Drawing 37m30s in 240px leaves 48px between 30m and 37m30s, so the two labels overlap.
    expect(axisMarks(2250, 240)).toEqual([0, 600, 1200, 2250])
    // 7m48s is 55px from 6m, so both fit.
    expect(axisMarks(468, 240)).toEqual([0, 120, 240, 360, 468])
  })

  it('길이가 없는 trace 에는 축을 그리지 않는다', () => {
    expect(axisMarks(0, 700)).toEqual([])
  })
})

describe('traceModel', () => {
  const model = traceModel(TRACE_NODES)

  it('프롬프트마다 루트가 하나씩 생긴다', () => {
    expect(model.roots.map((node) => node.span_id)).toEqual(['turn0001', 'turn0002'])
  })

  it('도는 실행에서는 형제를 도착 순으로 세운다', () => {
    // Spans are recorded only when a call ends. Ordering by start would insert long calls that end
    // late between rows already shown, so the screen jumps up and down during the run. Ordering by
    // end always appends new rows at the bottom.
    const nodes = [
      makeSpan({ span_id: 'turn', kind: 'turn', start: 0, end: 9 }),
      // A call that started first but ended late; this is where the two orders diverge.
      makeSpan({ span_id: 'slow', parent_span_id: 'turn', start: 1, end: 8 }),
      makeSpan({ span_id: 'quick', parent_span_id: 'turn', start: 2, end: 3 }),
    ]

    expect(
      traceModel(nodes)
        .children.get('turn')
        ?.map((node) => node.span_id),
    ).toEqual(['slow', 'quick'])
    expect(
      traceModel(nodes, 'end')
        .children.get('turn')
        ?.map((node) => node.span_id),
    ).toEqual(['quick', 'slow'])
  })

  it('도착 순으로 세워도 부모가 자식 뒤로 가지 않는다', () => {
    // A turn is recorded after all its calls end. Flat end order would push the turn behind its own
    // children, so the hierarchy is kept and only siblings are reordered.
    const nodes = [
      makeSpan({ span_id: 'turn', kind: 'turn', start: 0, end: 9 }),
      makeSpan({ span_id: 'child', parent_span_id: 'turn', start: 1, end: 2 }),
    ]

    expect(traceModel(nodes, 'end').ordered.map((node) => node.span_id)).toEqual(['turn', 'child'])
  })

  it('형제는 start 순이다 — 색인과 waterfall 이 같은 순서를 봐야 한다', () => {
    expect(model.children.get('turn0001')?.map((node) => node.span_id)).toEqual([
      'llm00001',
      'tool0001',
      'llm00002',
    ])
  })

  it('시간축 원점과 길이를 첫 시각과 마지막 끝에서 낸다', () => {
    expect(model.start).toBe(TRACE_NODES[0].start)
    expect(model.total).toBeCloseTo(13.568, 3)
  })

  it('부모가 목록에 없으면 루트로 둔다 — 매달아 두면 그 가지가 사라진다', () => {
    const orphan = makeSpan({ span_id: 'lost0001', parent_span_id: 'gone', start: 5, end: 6 })

    expect(traceModel([orphan]).roots.map((node) => node.span_id)).toEqual(['lost0001'])
  })

  it('깊이가 3단이어도 세운다 — 함수 툴이 안에서 모델을 부르면 그렇게 된다', () => {
    const deep = traceModel([
      makeSpan({ span_id: 'a', kind: 'turn', start: 0, end: 3 }),
      makeSpan({ span_id: 'b', parent_span_id: 'a', kind: 'tool', start: 1, end: 3 }),
      makeSpan({ span_id: 'c', parent_span_id: 'b', start: 2, end: 3 }),
    ])

    expect(deep.ordered.map((node) => node.span_id)).toEqual(['a', 'b', 'c'])
    expect(visibleRows(deep, new Set(['a', 'b']), null).map((row) => row.depth)).toEqual([0, 1, 2])
  })

  it('같은 인자로 다시 부른 툴에 표식을 켠다', () => {
    expect(model.repeated.has('tool0001')).toBe(false)
    expect(model.repeated.has('tool0002')).toBe(true)
  })

  it('ok 가 null 인 것은 실패로 접지 않는다 — 모르는 것이다', () => {
    const unknown = traceModel([makeSpan({ span_id: 'a', ok: null })])

    expect(failedCount(unknown.ordered)).toBe(0)
    expect(failedAncestry(unknown).size).toBe(0)
  })

  it('앞 호출과 같은 앞부분 메시지 수를 센다 — 그만큼은 이미 읽은 것이다', () => {
    // The first call has nothing before it to compare; the second call got the previous two back
    // as is.
    expect(model.carried.get('llm00001')).toBe(0)
    expect(model.carried.get('llm00002')).toBe(2)
  })

  it('turn 을 넘어온 대화도 잡는다 — 같은 부모 아래 앞 호출이 없으면 시각상 앞 호출과 견다', () => {
    expect(model.carried.get('llm00003')).toBe(4)
  })
})

describe('failedAncestry', () => {
  it('실패한 span 과 그 조상만 남긴다 — 조상을 빼면 어느 turn 의 실패인지 못 읽는다', () => {
    const model = traceModel([
      ...TRACE_NODES.slice(0, 4).map((node) =>
        node.span_id === 'llm00002' ? { ...node, ok: false } : node,
      ),
      ...TRACE_NODES.slice(4),
    ])

    expect(failedAncestry(model)).toEqual(new Set(['llm00002', 'turn0001']))
  })
})

describe('visibleRows', () => {
  const model = traceModel(TRACE_NODES)

  it('접힌 가지는 자식을 내지 않는다', () => {
    const rows = visibleRows(model, new Set(['turn0001']), null)

    expect(rows.map((row) => row.node.span_id)).toEqual([
      'turn0001',
      'llm00001',
      'tool0001',
      'llm00002',
      'turn0002',
    ])
  })

  it('필터가 걸리면 남긴 것만 낸다', () => {
    const rows = visibleRows(
      model,
      new Set(model.children.keys()),
      new Set(['turn0002', 'tool0002']),
    )

    expect(rows.map((row) => row.node.span_id)).toEqual(['turn0002', 'tool0002'])
  })
})

describe('kindColor · barClass', () => {
  it('step 은 아는 종류라 warn 을 쓴다 — 처음 보는 종류가 무채색으로 물러선다', () => {
    expect(kindColor('step')).toBe('amber')
    expect(barClass('step')).toBe('bg-warn')
    expect(kindColor('retrieval')).toBe('gray')
    expect(barClass('retrieval')).toBe('bg-subtle')
  })

  it('Claude Code 세션의 skill · mcp · subagent 는 종류마다 색이 다르고 막대는 tool 과 같다', () => {
    expect(['skill', 'mcp', 'subagent'].map(kindColor)).toEqual(['amber', 'pink', 'orange'])
    expect(['skill', 'mcp', 'subagent'].map(barClass)).toEqual(Array(3).fill(barClass('tool')))
  })
})

describe('step 이 낀 trace', () => {
  const model = traceModel(STEP_TRACE_NODES)

  it('turn → step → llm·tool 네 단으로 선다', () => {
    expect(model.roots.map((node) => node.span_id)).toEqual(['turn0001'])
    expect(model.children.get('turn0001')?.map((node) => node.span_id)).toEqual([
      'step0001',
      'step0002',
    ])
    expect(model.children.get('step0001')?.map((node) => node.span_id)).toEqual([
      'llm00001',
      'tool0001',
    ])
  })

  it('접기와 펼치기가 한 단 늘어난 깊이를 그대로 낸다', () => {
    const rows = visibleRows(model, new Set(['turn0001', 'step0001']), null)

    expect(rows.map((row) => [row.node.span_id, row.depth])).toEqual([
      ['turn0001', 0],
      ['step0001', 1],
      ['llm00001', 2],
      ['tool0001', 2],
      ['step0002', 1],
    ])
  })

  it('step 이 사이에 껴도 앞 호출에서 넘어온 대화를 잡는다', () => {
    // Each call has a different parent step, but a step is not a branch, so the call is compared
    // with the previous call under the same turn.
    expect(model.carried.get('llm00001')).toBe(0)
    expect(model.carried.get('llm00002')).toBe(2)
  })

  it('step 사이에 하위 에이전트가 껴도 본편 호출은 본편 앞 호출과 견준다', () => {
    // The call of a subagent turn started by step 1's tool comes right before step 2's call in
    // time. A step is not a branch, so the main call is compared with the previous call under the
    // same turn (llm00001), and the subagent's call with its own previous call (or the one before
    // it in time).
    const T0 = STEP_TRACE_NODES[0].start
    const sub = [
      makeSpan({
        span_id: 'subturn1',
        parent_span_id: 'tool0001',
        kind: 'turn',
        name: 'sub',
        start: T0 + 4.701,
        end: T0 + 4.704,
      }),
      makeSpan({
        span_id: 'substep1',
        parent_span_id: 'subturn1',
        kind: 'step',
        name: 'step 1',
        start: T0 + 4.701,
        end: T0 + 4.704,
      }),
      makeSpan({
        span_id: 'subllm01',
        parent_span_id: 'substep1',
        start: T0 + 4.702,
        end: T0 + 4.703,
        input: [{ role: 'user', content: '하위 과제' }],
      }),
    ]
    const nested = traceModel([...STEP_TRACE_NODES, ...sub])

    expect(nested.carriedFrom.get('llm00002')).toBe('llm00001')
    expect(nested.carried.get('llm00002')).toBe(2)
    expect(nested.carriedFrom.get('subllm01')).toBe('llm00001')
  })

  it('실패만 보기가 그 호출을 감싼 step 까지 남긴다', () => {
    const failed = traceModel(
      STEP_TRACE_NODES.map((node) => (node.span_id === 'tool0001' ? { ...node, ok: false } : node)),
    )

    expect(failedAncestry(failed)).toEqual(new Set(['tool0001', 'step0001', 'turn0001']))
  })
})

describe('toolCallIds', () => {
  it('output 의 tool_calls[].id 만 낸다 — 배열이 아니거나 id 가 문자열이 아니면 건너뛴다', () => {
    const call = (id: unknown) => ({ id, function: { name: 'bash', arguments: '{}' } })

    expect(
      toolCallIds(makeSpan({ span_id: 'a', output: { tool_calls: [call('call_1')] } })),
    ).toEqual(['call_1'])
    expect(
      toolCallIds(
        makeSpan({
          span_id: 'b',
          output: { tool_calls: [call(7), call(undefined), call('call_2')] },
        }),
      ),
    ).toEqual(['call_2'])
    expect(toolCallIds(makeSpan({ span_id: 'c', output: { tool_calls: 'call_1' } }))).toEqual([])
    expect(toolCallIds(makeSpan({ span_id: 'd', output: 'plain text' }))).toEqual([])
    expect(toolCallIds(makeSpan({ span_id: 'e', output: null }))).toEqual([])
  })
})

describe('replyMessageOf', () => {
  const reply = (output: unknown) => replyMessageOf(makeSpan({ span_id: 'a', output }))

  it('agent SDK 의 메시지 객체는 그대로 낸다', () => {
    const message = { role: 'assistant', content: '고친다', tool_calls: [{ id: 'call_1' }] }
    expect(reply(message)).toBe(message)
  })

  it('ATIF 투영의 글과 {message, reasoning} 은 assistant 메시지로 푼다', () => {
    expect(reply('고친다')).toEqual({ role: 'assistant', content: '고친다' })
    expect(reply({ message: '고친다', reasoning: '먼저 읽는다' })).toEqual({
      role: 'assistant',
      content: '고친다',
      reasoning: '먼저 읽는다',
    })
    // Steps with only reasoning and no text come with message null.
    expect(reply({ message: null, reasoning: '먼저 읽는다' })).toEqual({
      role: 'assistant',
      content: null,
      reasoning: '먼저 읽는다',
    })
  })

  it('객체가 아닌 값은 content 로 싣는다. `SpanNode.output` 은 모양을 좁히지 않은 칸이다', () => {
    expect(reply(3)).toEqual({ role: 'assistant', content: 3 })
    expect(reply(['a'])).toEqual({ role: 'assistant', content: ['a'] })
  })

  it('응답 글이 없는 호출은 null 이다', () => {
    expect(reply(null)).toBeNull()
    expect(reply('')).toBeNull()
  })
})

describe('pairedCall', () => {
  const model = traceModel(TRACE_NODES)
  const node = (id: string) => model.byId.get(id)!

  it('tool_call_id 로 요청한 llm 과 실행한 tool 을 잇는다', () => {
    expect(pairedCall(model, node('tool0001'), 'call_1')?.llm?.span_id).toBe('llm00001')
    expect(pairedCall(model, node('llm00001'), 'call_1')?.tool?.span_id).toBe('tool0001')
    expect(pairedCall(model, node('tool0002'), 'call_2')?.llm?.span_id).toBe('llm00003')
  })

  it('한쪽만 있는 id 는 그쪽만 든다 — 화면이 짝 없는 쪽을 글자로 남길 근거다', () => {
    const lone = traceModel(
      TRACE_NODES.map((one) =>
        one.span_id === 'tool0002' ? { ...one, tool_call_id: 'call_9' } : one,
      ),
    )
    expect(pairedCall(lone, lone.byId.get('tool0002')!, 'call_9')?.llm).toBeUndefined()
    expect(pairedCall(lone, lone.byId.get('tool0002')!, 'call_9')?.tool?.span_id).toBe('tool0002')
  })

  it('같은 id 라도 다른 turn 의 span 과는 짝이 되지 않는다', () => {
    // Providers that renumber from call_1 each turn send the same id in two turns; pairs stay
    // within one turn.
    const reused = traceModel(
      TRACE_NODES.map((one) => {
        if (one.span_id === 'llm00003') return { ...one, output: node('llm00001').output }
        if (one.span_id === 'tool0002') return { ...one, tool_call_id: 'call_1' }
        return one
      }),
    )
    expect(pairedCall(reused, reused.byId.get('tool0002')!, 'call_1')?.llm?.span_id).toBe(
      'llm00003',
    )
    expect(pairedCall(reused, reused.byId.get('llm00003')!, 'call_1')?.tool?.span_id).toBe(
      'tool0002',
    )
    expect(pairedCall(reused, reused.byId.get('tool0001')!, 'call_1')?.llm?.span_id).toBe(
      'llm00001',
    )
  })

  it('같은 turn 안에서 같은 id 를 여러 span 이 들면 시각상 앞의 것이 남는다', () => {
    const doubled = traceModel([
      ...TRACE_NODES,
      makeSpan({
        span_id: 'llm00005',
        parent_span_id: 'turn0001',
        start: TRACE_NODES[3].start + 0.5,
        end: TRACE_NODES[3].start + 0.6,
        output: node('llm00001').output,
      }),
    ])
    expect(pairedCall(doubled, doubled.byId.get('tool0001')!, 'call_1')?.llm?.span_id).toBe(
      'llm00001',
    )
  })

  it('tool_call_id 가 없는 tool 은 짝에 들지 않는다', () => {
    const loose = traceModel([makeSpan({ span_id: 'lone', kind: 'tool', tool_call_id: null })])
    expect(loose.calls.size).toBe(0)
  })
})

describe('sectionsOf', () => {
  it('turn · llm · 도구 호출만 input·output 구획을 갖고, error 는 값이 있을 때만 앞에 붙는다', () => {
    expect(sectionsOf(makeSpan({ span_id: 'a', kind: 'turn' }))).toEqual(['input', 'output'])
    expect(
      sectionsOf(
        makeSpan({ span_id: 'b', kind: 'llm', input: [], output: '고친다', error: 'ReadTimeout' }),
      ),
    ).toEqual(['error', 'input', 'output'])
    expect(
      sectionsOf(makeSpan({ span_id: 'f', kind: 'llm', input: null, output: '고친다' })),
    ).toEqual(['output'])
    // Calls that only used tools without text draw no output section, so there is no chip.
    expect(sectionsOf(makeSpan({ span_id: 'g', kind: 'llm', input: [], output: null }))).toEqual([
      'input',
    ])
    expect(sectionsOf(makeSpan({ span_id: 'c', kind: 'step' }))).toEqual([])
    expect(sectionsOf(makeSpan({ span_id: 'd', kind: 'retrieval', error: 'boom' }))).toEqual([
      'error',
    ])
    expect(sectionsOf(makeSpan({ span_id: 'e', kind: 'mcp' }))).toEqual(['input', 'output'])
  })
})

describe('placeInherited (#446)', () => {
  const grand = { run_id: 'g', trial: 'g-trial' }
  const parent = { run_id: 'p', trial: 'p-trial' }

  it('물려받은 실행마다 다음 실행의 첫 시작에 닿게 옮기고 길이는 그대로 둔다', () => {
    const placed = placeInherited([
      makeSpan({ span_id: 'g1', start: 10, end: 20, inherited_from: grand }),
      makeSpan({ span_id: 'g2', start: 25, end: 30, inherited_from: grand }),
      makeSpan({ span_id: 'p1', start: 5000, end: 5004, inherited_from: parent }),
      makeSpan({ span_id: 'own', start: 90000, end: 90010 }),
    ])

    expect(placed.map((node) => [node.span_id, node.start, node.end])).toEqual([
      ['g1', 89976, 89986],
      ['g2', 89991, 89996],
      ['p1', 89996, 90000],
      ['own', 90000, 90010],
    ])
    expect(placed.filter(isInherited).map((node) => node.span_id)).toEqual(['g1', 'g2', 'p1'])
  })

  it('물려받은 span 이 없으면 받은 배열을 그대로 준다', () => {
    const nodes = [makeSpan({ span_id: 'own' })]

    expect(placeInherited(nodes)).toBe(nodes)
  })
})

describe('outcomeOf', () => {
  it('연속 점수 trial 은 통과와 실패 대신 데이터셋 단위의 reward 값을 적는다', () => {
    expect(outcomeOf({ resolved: false, reward: 0.62, scoring: REVIEWBENCH })).toEqual({
      label: 'reward 62.0',
      tone: 'bg-warn-weak text-warn',
    })
    expect(outcomeOf({ resolved: false, reward: 0.62, scoring: ACCURACY }).label).toBe('failed')
  })
})
