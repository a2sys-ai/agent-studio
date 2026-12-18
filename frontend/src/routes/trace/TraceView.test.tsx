import { QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { SpanNode } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { seconds } from '@/routes/trace/format'
import { TraceView } from '@/routes/trace/TraceView'
import { REVIEWBENCH } from '@/test/scoring'
import { chooseOption } from '@/test/select'
import { SIGNED_IN_ME } from '@/test/setup'
import { makeSpan, makeUsage, STEP_TRACE, STEP_TRACE_NODES, TRACE, TRACE_NODES } from '@/test/trace'
import { tr, trPattern } from '@/test/tr'

const RUN_ID = '11111111-2222-3333-4444-555555555555'
const TRIAL = 'hello-world__probe'

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

/** The trace takes a separate path through GCS and BigQuery, so it is stubbed apart from the
 * containing screen. */
function stubTrace(
  trace?: Response | (() => Response),
  span?: Response,
  inherited?: () => Response,
) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
      // The single body URL contains the list URL as a prefix, so the longer one is checked first.
      if (url.includes('/trace/span')) {
        if (!span) throw new Error(`stub 되지 않은 요청: ${url}`)
        return span
      }
      // Inherited spans exist only on fork trials; other trials get an empty list.
      if (url.includes('/trace/inherited')) return inherited ? inherited() : json([])
      // Tests that refetch per interval build a new response each time; a Response body is read
      // only once.
      if (url.includes('/trace'))
        return (typeof trace === 'function' ? trace() : trace) ?? json(TRACE)
      // Trials nobody forked have no rollout; with no fork to compare, the span tree opens.
      if (url.includes('/rollout')) return json({ message: 'not registered' }, 404)
      throw new Error(`stub 되지 않은 요청: ${url}`)
    }),
  )
}

/** URLs fetch received, to check which requests went out. */
function requested() {
  return (fetch as unknown as { mock: { calls: [RequestInfo | URL][] } }).mock.calls.map(
    ([input]) =>
      typeof input === 'string' ? input : input instanceof URL ? input.href : input.url,
  )
}

/** The containing screen decides whether the run is running and passes it down as is. */
function viewOf(
  client: ReturnType<typeof createQueryClient>,
  options: {
    trial?: string
    live?: boolean
    collectsTrace?: boolean
    runtime?: string | null
    forked?: boolean | undefined
    span?: string | null
    testsFailed?: { count: number; overviewTo: string } | null
  } = {},
) {
  const { trial = TRIAL, live = false, collectsTrace = true, runtime = 'terminus-2' } = options
  // A default in the parameter would turn a passed undefined (fork unknown) into the default too.
  const forked = 'forked' in options ? options.forked : false
  return (
    <QueryClientProvider client={client}>
      <TraceView
        runId={RUN_ID}
        trial={trial}
        live={live}
        collectsTrace={collectsTrace}
        runtime={runtime}
        forked={forked}
        span={options.span}
        testsFailed={options.testsFailed}
      />
    </QueryClientProvider>
  )
}

function renderView(options: Parameters<typeof viewOf>[1] = {}) {
  return render(viewOf(createQueryClient(), options))
}

/** Index rows; minimap bars are buttons pointing at the same spans, so search only the index. */
function rows() {
  return within(screen.getByRole('group', { name: tr('trace.tree.spanIndex') })).getAllByRole(
    'button',
  )
}

/** Expand the collapsed Timeline and return its strip. */
async function openTimeline() {
  await userEvent.click(screen.getByRole('button', { name: 'Timeline' }))
  return screen.getByRole('region', { name: tr('trace.explorer.totals') })
}

function row(pattern: RegExp) {
  const found = rows().find((button) => pattern.test(button.textContent ?? ''))
  if (!found) throw new Error(`색인에 ${pattern} 행이 없다`)
  return found
}

/** The `tool_call_id …` lines of tool spans; the same label on message cards has no value after
 * it, so it does not match. */
function callLines() {
  return screen
    .getAllByText((_, element) => /^tool_call_id\s\S/.test(element?.textContent ?? ''), {
      selector: 'p',
    })
    .map((line) => line.textContent)
}

/** The span picked in the detail; the picked tree row gets the same surface. */
function picked() {
  return rows().filter((button) => button.className.includes('bg-primary-weak'))
}

function failed(nodes: SpanNode[]) {
  return nodes.map((node) =>
    node.span_id === 'llm00002' ? { ...node, ok: false, error: 'ReadTimeout' } : node,
  )
}

describe('TraceView', () => {
  beforeEach(() => stubTrace())

  it('turn · llm · tool 을 계층과 시간축으로 함께 그린다', async () => {
    renderView()

    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })
    // Each prompt creates one root, so there are two turns.
    expect(rows()).toHaveLength(TRACE_NODES.length)
    expect(row(/turn.*coding-agent/)).toBeInTheDocument()
    expect(row(/llm.*kimi-k2.*4\.69s/)).toBeInTheDocument()
    expect(row(/tool.*write_file.*1ms/)).toBeInTheDocument()
  })

  it('turn 줄은 이름 뒤에 그 안의 llm, tool 호출 수를 적고, 실패가 든 turn 에는 failed 를 붙인다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'tool0002' ? { ...node, ok: false } : node,
        ),
      }),
    )
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    const [first, second] = rows().filter((button) => /^turn/.test(button.textContent ?? ''))
    expect(first).toHaveTextContent('· llm 2 · tool 1')
    expect(first).not.toHaveTextContent('failed')
    expect(second).toHaveTextContent('· llm 2 · tool 1 · failed')
    // A turn containing a failure has a red name too; the call count stays gray.
    const name = (button: HTMLElement) => within(button).getByText(/· llm/).parentElement
    expect(name(second)).toHaveClass('text-crit')
    expect(name(first)).not.toHaveClass('text-crit')
    // Success, failure and no-record markers exist only in Compare's Trace comparison.
    const index = screen.getByRole('group', { name: tr('trace.tree.spanIndex') })
    expect(within(index).queryByLabelText(tr('trace.tree.succeeded'))).not.toBeInTheDocument()
    expect(within(index).queryByLabelText(tr('trace.tree.noOutcome'))).not.toBeInTheDocument()
  })

  it('주소의 span 을 처음 고르고, 값이 바뀌면 그 span 으로 옮긴다', async () => {
    const client = createQueryClient()
    const { rerender } = render(viewOf(client, { span: 'tool0001' }))

    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })
    expect(picked().map((button) => button.textContent)).toEqual([
      expect.stringMatching(/tool.*write_file/),
    ])

    rerender(viewOf(client, { span: 'turn0002' }))
    const second = TRACE_NODES.findIndex((node) => node.span_id === 'turn0002')
    await waitFor(() => expect(picked().map((button) => rows().indexOf(button))).toEqual([second]))
  })

  it('루트 turn 마다 행을 덩이로 갈라 턴 경계를 낸다', async () => {
    renderView()
    await screen.findByText('input · prompt')

    // Each chunk is one prompt; joined flat, where a turn ends would be unreadable.
    const groups = [...screen.getByRole('group', { name: tr('trace.tree.spanIndex') }).children]
    expect(groups).toHaveLength(2)
    expect(groups.map((group) => group.children.length)).toEqual([4, 4])
  })

  it('열자마자 첫 turn 을 펴 둔다', async () => {
    renderView()

    expect(await screen.findByText('input · prompt')).toBeInTheDocument()
    expect(screen.getByText('probe.txt 에 12 바이트를 쓴다.')).toBeInTheDocument()
    // Start is relative to the trace's first span; raw epoch seconds would be unreadable.
    expect(screen.getByText('start +0ms')).toBeInTheDocument()
  })

  it('tool 을 고르면 그 호출의 인자와 결과를 편다', async () => {
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(row(/tool.*write_file/))

    expect(await screen.findByText('input · arguments')).toBeInTheDocument()
    // This value must equal the preceding llm span's tool_calls[].id to link call and result.
    expect(callLines()).toEqual(['tool_call_id call_1'])
    expect(screen.getByText('{"path": "probe.txt"}')).toBeInTheDocument()
  })

  it('llm 호출은 앞 호출에서 넘어온 대화를 접고 새로 붙은 것만 편다', async () => {
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(row(/llm.*kimi-k2.*1\.21s/))

    expect(await screen.findByText('이전 호출에서 이어진 메시지 2개')).toBeInTheDocument()
    expect(screen.getByText('system, user')).toBeInTheDocument()
    expect(screen.getByText('messages 4 · new 2')).toBeInTheDocument()
  })

  it('같은 인자로 다시 부른 툴에 표식을 켠다', async () => {
    renderView()
    await screen.findByText('input · prompt')

    const [first, second] = rows().filter((button) => /write_file/.test(button.textContent ?? ''))

    const marker = '[title="같은 인자로 다시 호출한 tool"]'
    expect(first.querySelector(marker)).toBeNull()
    expect(second.querySelector(marker)).not.toBeNull()
  })

  describe('처리 모델이 여럿인 trace (#531)', () => {
    const P0 = 'router-lab/slimwise-p0'
    const P50 = 'router-lab/slimwise-p50'

    /** The first turn's llm was served by P0 and the second turn's by `second`. */
    function served(second: string) {
      return {
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.kind !== 'llm'
            ? node
            : { ...node, served_model: node.parent_span_id === 'turn0001' ? P0 : second },
        ),
      }
    }

    it('미니맵이 llm 을 모델마다 갈라 적고 트리는 모든 모델의 span 을 보인다', async () => {
      stubTrace(json(served(P50)))
      renderView()
      await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

      const timeline = await openTimeline()
      expect(timeline).toHaveTextContent(`llm ${P0} 2`)
      expect(timeline).toHaveTextContent(`llm ${P50} 2`)
      expect(rows()).toHaveLength(TRACE_NODES.length)
      expect(within(row(/llm.*kimi-k2.*4\.69s/)).getByTitle(P0)).toBeInTheDocument()
    })

    /** Whether each index row is drawn dimmed; tree order is turn1(llm, tool, llm),
     * turn2(llm, tool, llm). */
    // opacity-35 on the chip cell goes only on rows dimmed by serving model; text color also
    // applies to inheriting rows.
    const dimmed = () => rows().map((button) => button.children[1].classList.contains('opacity-35'))

    it('모델 하나를 고르면 트리는 그대로 두고 다른 모델의 span 만 흐리게 그린다', async () => {
      stubTrace(json(served(P50)))
      renderView()
      await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

      await chooseOption(tr('trace.explorer.servedModel'), P50)

      // Not hidden; that another model's calls came in between must remain visible.
      expect(rows()).toHaveLength(TRACE_NODES.length)
      // The first turn, run only by P0, is dimmed; P50's llm, that call's tool and its turn stay.
      expect(dimmed()).toEqual([true, true, true, true, false, false, false, false])

      await chooseOption(tr('trace.explorer.servedModel'), 'all models')
      expect(dimmed().some(Boolean)).toBe(false)
    })

    it('도구 호출 id 가 없는 tool 은 같은 스텝의 llm 을 따라 흐리지 않는다', async () => {
      // terminus-2 llm spans carry no tool call id; pairs connect only through the step.
      const step = (node: SpanNode) =>
        node.parent_span_id === 'turn0001'
          ? { part: 0, step_id: 1 }
          : { part: 0, step_id: node.span_id === 'llm00004' ? 3 : 2 }
      const nodes = served(P50).nodes.map((node) =>
        node.kind === 'turn' ? node : { ...node, input: null, output: null, step: step(node) },
      )
      stubTrace(json({ ...TRACE, nodes }))
      renderView()
      await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

      await chooseOption(tr('trace.explorer.servedModel'), P50)

      expect(dimmed()).toEqual([true, true, true, true, false, false, false, false])
    })

    it('처리 모델이 하나뿐인 trace 는 지금 화면 그대로다', async () => {
      stubTrace(json(served(P0)))
      renderView()
      await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

      expect(
        screen.queryByRole('combobox', { name: tr('trace.explorer.servedModel') }),
      ).not.toBeInTheDocument()
      const timeline = await openTimeline()
      expect(timeline).not.toHaveTextContent(P0)
      expect(timeline.querySelectorAll('.top-\\[23px\\]').length).toBeGreaterThan(0)
    })
  })

  it('step 을 처음 보는 종류로 다루지 않는다', async () => {
    stubTrace(json(STEP_TRACE))
    renderView()
    await screen.findByText('input · prompt')

    // The root and the steps under it are expanded; expanding only steps would fill the first
    // screen with step rows.
    expect(rows()).toHaveLength(STEP_TRACE_NODES.length)
    await userEvent.click(row(/step 1/))

    // The legend has the same word, so the unknown-kind note is told apart by its body.
    expect(screen.queryByText(/화면이 해석하지 않고/)).not.toBeInTheDocument()
    expect(screen.queryByText('raw')).not.toBeInTheDocument()
    expect(screen.getByText(/안쪽 span 2건/)).toBeInTheDocument()
    expect(screen.getByText(trPattern('trace.node.stepEmpty'))).toBeInTheDocument()

    // The minimap draws steps in their own lane; wrapping children by time like turns would bury
    // them in overlap.
    const timeline = await openTimeline()
    expect(timeline?.querySelectorAll('.top-\\[13px\\]')).toHaveLength(2)
    expect(timeline?.textContent).toContain('step')
  })

  it('값이 실린 step 은 담긴 것을 그대로 편다', async () => {
    // The storage column has no constraint, so both fields may come filled; assuming empty would
    // make the screen hide that.
    stubTrace(
      json({
        ...STEP_TRACE,
        nodes: STEP_TRACE_NODES.map((node) =>
          node.span_id === 'step0001' ? { ...node, output: 'carried body' } : node,
        ),
      }),
    )
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(row(/step 1/))

    expect(screen.getByText(/carried body/)).toBeInTheDocument()
    expect(screen.queryByText(trPattern('trace.node.stepEmpty'))).not.toBeInTheDocument()
  })

  it('step 이 늘어도 토큰과 비용 합계가 움직이지 않는다', async () => {
    stubTrace(json(STEP_TRACE))
    renderView()
    await screen.findByText('input · prompt')

    // Only the two llm spans carry usage; a step slipping in as 0 would change this value.
    const strip = await openTimeline()
    expect(strip?.textContent).toContain('step 2')
    expect(strip?.textContent).toContain('1,252')
    expect(strip?.textContent).toContain('$0.001722')
  })

  it('실패한 span 은 행 전체로 말하고, 실패만 보기가 조상까지 남긴다', async () => {
    stubTrace(json({ ...TRACE, nodes: failed(TRACE_NODES) }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    expect(row(/llm.*kimi-k2.*1\.21s/).className).toContain('text-crit')
    // With a failure, that span is picked first, so the failed call's error shows on opening.
    expect(picked()).toEqual([row(/llm.*kimi-k2.*1\.21s/)])
    expect(screen.getByText('ReadTimeout')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('radio', { name: /failed/ }))

    // Without ancestors, which turn failed would be unreadable.
    expect(rows().map((button) => button.textContent)).toHaveLength(2)
    expect(row(/turn.*coding-agent/)).toBeInTheDocument()
  })

  it('실패가 없는 trace 에서는 실패만 보기를 누를 수 없다', async () => {
    renderView()
    await screen.findByText('input · prompt')

    expect(screen.getByRole('radio', { name: /failed/ })).toBeDisabled()
  })

  it('구획 머리를 누르면 접히고, 접힘은 span 을 옮겨도 남는다', async () => {
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(screen.getByRole('button', { name: /input · prompt/ }))

    // The collapsed header keeps only the size, so the length is known without expanding.
    expect(screen.getByText(tr('trace.node.folded', { size: '23 chars' }))).toBeInTheDocument()
    expect(screen.queryByText('probe.txt 에 12 바이트를 쓴다.')).not.toBeInTheDocument()
    expect(screen.getByText('wrote 12 bytes')).toBeInTheDocument()

    // Used to read only results while moving between spans with output expanded, so input follows
    // collapsed.
    await userEvent.click(row(/llm.*kimi-k2.*4\.69s/))

    expect(
      await screen.findByText(tr('trace.node.folded', { size: 'messages 2' })),
    ).toBeInTheDocument()
    expect(screen.getByText('output · assistant')).toBeInTheDocument()
    expect(screen.queryByText('You are a coding agent.')).not.toBeInTheDocument()
  })

  it('이전·다음이 전체 순서로 옮기고 트리의 여닫힘은 건드리지 않는다', async () => {
    renderView()
    await screen.findByText('input · prompt')
    expect(screen.getByTitle(tr('trace.explorer.prevSpan'))).toBeDisabled()

    await userEvent.click(screen.getByTitle(tr('trace.explorer.nextSpan')))

    expect(picked()).toEqual([row(/llm.*kimi-k2.*4\.69s/)])
    // Tree selection toggles the parent, but moving only changes selection; otherwise the turn
    // would collapse and rows vanish.
    expect(rows()).toHaveLength(TRACE_NODES.length)

    await userEvent.click(screen.getByTitle(tr('trace.explorer.prevSpan')))
    expect(picked()).toEqual([rows()[0]])

    // ↓ moves the same way.
    await userEvent.keyboard('{ArrowDown}{ArrowDown}')
    expect(picked()).toEqual([rows()[2]])
  })

  it('숨겨진 동안은 ↑↓ 를 받지 않아 다른 탭의 스크롤을 막지 않는다', async () => {
    const { container } = renderView()
    await screen.findByText('input · prompt')
    const before = picked()

    // The problem screen keeps the Trace panel hidden when switching to another tab.
    container.hidden = true
    expect(fireEvent.keyDown(document.body, { key: 'ArrowDown' })).toBe(true)

    container.hidden = false
    expect(picked()).toEqual(before)
  })

  it('tool_call_id 로 요청한 llm 과 실행한 tool 을 오간다', async () => {
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(row(/tool.*write_file.*1ms/))
    await userEvent.click(await screen.findByTitle(tr('trace.node.jumpToRequester')))

    expect(picked()).toEqual([rows()[1]])
    expect(screen.getByText('output · assistant')).toBeInTheDocument()

    // Back from the output's tool_calls. The same id in earlier conversation carried in input is a
    // link too.
    const back = screen.getAllByTitle(tr('trace.node.jumpToExecutor'))
    await userEvent.click(back[back.length - 1])

    expect(picked()).toEqual([rows()[2]])
    expect(screen.getByText('input · arguments')).toBeInTheDocument()
  })

  it('짝이 없는 tool_call_id 는 글자로 남는다', async () => {
    // No llm requested call_9; the second write_file is that one.
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'tool0002' ? { ...node, tool_call_id: 'call_9' } : node,
        ),
      }),
    )
    renderView()
    await screen.findByText('input · prompt')

    const [, second] = rows().filter((button) => /write_file/.test(button.textContent ?? ''))
    await userEvent.click(second)

    expect(await screen.findByText('tool_call_id call_9')).toBeInTheDocument()
    expect(screen.queryByTitle(tr('trace.node.jumpToRequester'))).not.toBeInTheDocument()
  })

  it('tool_calls 의 빈 항목은 건너뛴다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'llm00001'
            ? {
                ...node,
                output: {
                  ...(node.output as object),
                  tool_calls: [
                    null,
                    {
                      id: 'call_1',
                      function: { name: 'write_file', arguments: '{"path": "probe.txt"}' },
                    },
                  ],
                },
              }
            : node,
        ),
      }),
    )
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(rows()[1])

    expect(await screen.findByText('tool_calls 1')).toBeInTheDocument()
    expect(screen.getByText(/write_file \{"path": "probe.txt"\}/)).toBeInTheDocument()
  })

  it('배열이 아닌 tool_calls 는 건너뛰고 응답 글을 보인다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'llm00001'
            ? { ...node, output: { role: 'assistant', content: '완료', tool_calls: {} } }
            : node,
        ),
      }),
    )
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(rows()[1])

    expect(await screen.findByText('완료')).toBeInTheDocument()
    expect(screen.queryByText(/^tool_calls /)).not.toBeInTheDocument()
  })

  it('span 이 없는 실행은 폴백 없이 그 사실을 적는다', async () => {
    stubTrace(json({ trace_id: null, nodes: [] }))
    renderView()

    expect(await screen.findByText(tr('trace.view.noSpansTitle'))).toBeInTheDocument()
    expect(screen.getByText(trPattern('trace.view.noSpansBody'))).toBeInTheDocument()
    expect(
      screen.queryByRole('group', { name: tr('trace.tree.spanIndex') }),
    ).not.toBeInTheDocument()
  })

  it('span 을 약속하지 않는 runtime 에는 수집 스위치를 안내하지 않는다', async () => {
    stubTrace(json({ trace_id: null, nodes: [] }))
    renderView({ collectsTrace: false })

    // A runtime whose contract compliance we cannot vouch for. Telling the viewer to turn on the
    // deployment setting would be wrong, sending them to look for something already on.
    expect(await screen.findByText(tr('trace.view.noPromiseTitle'))).toBeInTheDocument()
    expect(screen.queryByText(trPattern('trace.view.noSpansBody'))).not.toBeInTheDocument()
    // Shows where the record is and the runtime; the runtime is an identifier, so it is monospace.
    expect(screen.getByText(trPattern('trace.view.noPromiseBody'))).toBeInTheDocument()
    expect(screen.getByText('(terminus-2)')).toHaveClass('font-mono')
    expect(screen.queryByText(/Files 탭/)).not.toBeInTheDocument()
  })

  it('span 목록은 모든 행만큼 늘어 안쪽 스크롤로 자르지 않는다', async () => {
    renderView()
    const index = await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    expect(index.parentElement?.className).not.toMatch(/max-h/)
    expect(screen.getByText(tr('trace.explorer.treeHint'))).toBeInTheDocument()
  })

  it('상세 카드의 칸은 카드 폭 안에 들고, 오류 문구는 산세리프다', async () => {
    stubTrace(json({ ...TRACE, nodes: failed(TRACE_NODES) }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    const grid = document.querySelector('[data-slot=statistic]')?.parentElement
    expect(grid).toHaveClass('min-w-0')
    expect(grid?.className).toContain('grid-cols-[minmax(0,1fr)]')
    const message = screen.getByText('ReadTimeout')
    expect(message).not.toHaveClass('font-mono')
  })

  it('끝나지 않은 span 의 진행 시간 값은 글자라 고정폭을 쓰지 않는다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'llm00002' ? { ...node, ok: null, end: node.start } : node,
        ),
      }),
    )
    renderView({ live: true })
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    // The duration cell turns into an ellipsis, so the row is found by its title.
    const open = rows().find((button) => /llm.*kimi-k2.*0ms/.test(button.title))!
    expect(within(open).getByLabelText(tr('trace.tree.inProgress'))).toBeInTheDocument()
    expect(within(open).queryByText('1.21s')).not.toBeInTheDocument()
    await userEvent.click(open)
    expect(screen.getByText(tr('trace.tree.inProgress'), { selector: 'span' })).toHaveClass(
      'font-sans',
    )
  })

  it('끝난 실행에서는 결과를 모르는 span 도 소요 시간을 적는다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'llm00002' ? { ...node, ok: null } : node,
        ),
      }),
    )
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    expect(row(/llm.*kimi-k2.*1\.21s/)).toBeInTheDocument()
  })

  it('출력이 빈 도구 span 은 결과 칸에 실패 사유를 적는다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'tool0001'
            ? { ...node, ok: false, output: null, error: 'denied' }
            : node,
        ),
      }),
    )
    renderView({ span: 'tool0001' })

    const result = await screen.findByText('output · result')
    expect(
      within(result.closest('[data-section="output"]') as HTMLElement).getByText('denied'),
    ).toBeInTheDocument()
  })

  it('조건에 맞는 span 이 없으면 트리 자리에 그렇게 적는다', async () => {
    stubTrace(json({ ...TRACE, nodes: TRACE_NODES.filter((node) => node.kind !== 'tool') }))
    renderView()
    await screen.findByText('input · prompt')

    await userEvent.click(screen.getByRole('radio', { name: 'tool' }))

    expect(await screen.findByText(tr('trace.explorer.noMatch'))).toBeInTheDocument()
  })

  it('trace 를 못 읽으면 그 사유를 적는다', async () => {
    stubTrace(json({ code: 'not_found', message: '산출물이 없습니다' }, 404))
    renderView()

    expect(await screen.findByText(tr('trace.view.loadFailed'))).toBeInTheDocument()
    expect(screen.getByText('산출물이 없습니다')).toBeInTheDocument()
  })

  it('도는 실행의 trace 는 에이전트가 아직 돌고 있음을 알린다', async () => {
    // Running calls have no span: the agent records once when a call returns, with no record at
    // the start. So only calls finished so far show, and a sentence says more are coming.
    stubTrace()
    renderView({ live: true })

    expect(await screen.findByText(tr('trace.explorer.live'))).toBeInTheDocument()
    // Without how many have arrived, a stalled screen and a running one look the same.
    const strip = screen.getByRole('region', { name: tr('trace.explorer.totals') })
    expect(strip.textContent).toContain(`${TRACE_NODES.length} spans`)
  })

  it('끝난 실행의 trace 에는 진행 중 안내를 띄우지 않는다', async () => {
    stubTrace()
    renderView()

    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })
    expect(screen.queryByText(tr('trace.explorer.live'))).not.toBeInTheDocument()
  })

  it('trial 이름이 없으면 조회하지 않는다', async () => {
    renderView({ trial: '' })

    expect(await screen.findByText(tr('trace.view.noTrialTitle'))).toBeInTheDocument()
    const urls = vi
      .mocked(fetch)
      .mock.calls.map(([input]) =>
        typeof input === 'string' ? input : input instanceof URL ? input.href : input.url,
      )
    expect(urls.filter((url) => url.includes('/trace'))).toEqual([])
  })
})

describe('잘린 본문', () => {
  // The server sent only the head and tail of llm00004's input; head-and-tail text comes as an
  // unparsed string.
  const cut = TRACE_NODES.map((node) =>
    node.span_id === 'llm00004'
      ? {
          ...node,
          input: '[{"role": "system", "content": "You a…[중간 4,960자 잘림]…"}]',
          input_chars: 5_000,
          input_truncated: true,
        }
      : node,
  )
  const whole = TRACE_NODES.find((node) => node.span_id === 'llm00004')!

  it('잘렸다고 알리고, 전체 받기를 누르면 그 span 만 받아 원문으로 그린다', async () => {
    stubTrace(json({ ...TRACE, nodes: cut }), json(whole))
    renderView()
    await screen.findByText('input · prompt')

    const llm = rows().filter((button) => /kimi-k2/.test(button.textContent ?? ''))
    await userEvent.click(llm[llm.length - 1])

    expect(await screen.findByText(/본문이 잘렸습니다/)).toBeInTheDocument()
    expect(screen.getByText(/input 5,000 chars/)).toBeInTheDocument()
    expect(screen.getByText(/목록에는 긴 텍스트의 앞뒤만 포함됩니다/)).toBeInTheDocument()
    expect(screen.getByText(tr('trace.node.notMessages'))).toBeInTheDocument()
    expect(requested().some((url) => url.includes('/trace/span'))).toBe(false)

    await userEvent.click(screen.getByRole('button', { name: tr('trace.node.fetchAll') }))

    // A single fetch arriving redraws the body rows, so a node found earlier is replaced meanwhile.
    // Asserting on a node grabbed with findBy would hold the replaced one and vary per lookup, so
    // it is found again inside the assertion, as the pair link test after the same click does.
    await userEvent.click(
      await screen.findByRole('button', { name: /이전 호출에서 이어진 메시지/ }),
    )
    await waitFor(() => expect(screen.getByText('You are a coding agent.')).toBeInTheDocument())
    expect(screen.queryByText(/본문이 잘렸습니다/)).not.toBeInTheDocument()
    const body = requested().find((url) => url.includes('/trace/span'))
    expect(body).toContain(`trial=${TRIAL}`)
    expect(body).toContain('span_id=llm00004')
  })

  it('전체 받기는 본문 밖의 칸도 단건 값으로 바꾼다', async () => {
    // error was truncated in the list too; the original the single fetch recovered must reach the
    // screen. If the pairing loop ran after the list arrived, only the single fetch has serving
    // values.
    const serving = { queued: 0.002, prefill: 0.05, decode: 1.1, first_token: null, total: 1.16 }
    const listedCut = cut.map((node) =>
      node.span_id === 'llm00004' ? { ...node, error: 'Trace…[중간 90자 잘림]…end' } : node,
    )
    stubTrace(
      json({ ...TRACE, nodes: listedCut }),
      json({ ...whole, error: 'Traceback full end', serving }),
    )
    renderView()
    await screen.findByText('input · prompt')
    const llm = rows().filter((button) => /kimi-k2/.test(button.textContent ?? ''))
    await userEvent.click(llm[llm.length - 1])
    expect(await screen.findByText('Trace…[중간 90자 잘림]…end')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: tr('trace.node.fetchAll') }))

    await waitFor(() => expect(screen.getByText('Traceback full end')).toBeInTheDocument())
  })

  it('단건까지 받아도 잘린 span 은 표식만 남기고 버튼을 접는다', async () => {
    // A 52MB tool output really occurred. Very large rows are not served whole, so the single
    // fetch has a cap too.
    const still = {
      ...whole,
      input: '[{"role": "system", "content": "You a',
      input_chars: 60_000_000,
      input_truncated: true,
    }
    stubTrace(json({ ...TRACE, nodes: cut }), json(still))
    renderView()
    await screen.findByText('input · prompt')
    const llm = rows().filter((button) => /kimi-k2/.test(button.textContent ?? ''))
    await userEvent.click(llm[llm.length - 1])

    await userEvent.click(await screen.findByRole('button', { name: tr('trace.node.fetchAll') }))

    expect(await screen.findByText(trPattern('trace.node.truncatedLimit'))).toBeInTheDocument()
    expect(screen.getByText(/input 60,000,000 chars/)).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: tr('trace.node.fetchAll') }),
    ).not.toBeInTheDocument()
  })

  it('한 span 에서 전체 받기를 눌러도 다음 잘린 span 은 누르기 전까지 받지 않는다', async () => {
    // The single-span view reuses the same component across spans. Remembering only that it was
    // pressed would fetch the next truncated span in full unpressed, and those responses are
    // several MB per span.
    const twoCut = cut.map((node) =>
      node.span_id === 'llm00001'
        ? {
            ...node,
            input: '[{"role": "system", "content": "You a',
            input_chars: 4_000,
            input_truncated: true,
          }
        : node,
    )
    stubTrace(json({ ...TRACE, nodes: twoCut }), json(whole))
    renderView()
    await screen.findByText('input · prompt')

    const llm = rows().filter((button) => /kimi-k2/.test(button.textContent ?? ''))
    await userEvent.click(llm[llm.length - 1])
    await userEvent.click(await screen.findByRole('button', { name: tr('trace.node.fetchAll') }))
    await userEvent.click(
      await screen.findByRole('button', { name: /이전 호출에서 이어진 메시지/ }),
    )
    await screen.findByText('You are a coding agent.')
    const afterFirst = requested().filter((url) => url.includes('/trace/span')).length

    await userEvent.click(llm[0])

    expect(await screen.findByText(/input 4,000 chars/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: tr('trace.node.fetchAll') })).toBeInTheDocument()
    expect(requested().filter((url) => url.includes('/trace/span')).length).toBe(afterFirst)
  })

  it('전체 받기가 실패하면 다시 눌러 한 번 더 받는다', async () => {
    // After a failure wantedFor is still this span, so setting state again does not rerun the
    // query.
    let spanCalls = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
        if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
        if (url.includes('/trace/span')) {
          spanCalls += 1
          // 4xx is not retried automatically, so the first failure is final.
          return spanCalls === 1 ? json({ message: 'too large' }, 422) : json(whole)
        }
        if (url.includes('/trace/inherited')) return json([])
        if (url.includes('/trace')) return json({ ...TRACE, nodes: cut })
        throw new Error(`stub 되지 않은 요청: ${url}`)
      }),
    )
    renderView()
    await screen.findByText('input · prompt')
    const llm = rows().filter((button) => /kimi-k2/.test(button.textContent ?? ''))
    await userEvent.click(llm[llm.length - 1])

    await userEvent.click(await screen.findByRole('button', { name: tr('trace.node.fetchAll') }))
    expect(await screen.findByText(/전체를 불러오지 못했습니다/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: tr('trace.node.fetchAll') }))

    await userEvent.click(
      await screen.findByRole('button', { name: /이전 호출에서 이어진 메시지/ }),
    )
    expect(await screen.findByText('You are a coding agent.')).toBeInTheDocument()
    expect(spanCalls).toBe(2)
  })

  it('전체 받기로 받아 온 본문이 짝 링크까지 되살린다', async () => {
    // A truncated output does not parse as JSON, so tool_calls disappear and the jump link of the
    // tool span pointing at that call breaks. Unless the model is rebuilt from the original, it
    // stays broken even after fetching in full.
    const full = TRACE_NODES.find((node) => node.span_id === 'llm00001')!
    const cutOutput = TRACE_NODES.map((node) =>
      node.span_id === 'llm00001'
        ? {
            ...node,
            output: '{"role": "assistant", "tool_ca',
            output_chars: 5_000,
            output_truncated: true,
          }
        : node,
    )
    stubTrace(json({ ...TRACE, nodes: cutOutput }), json(full))
    renderView()
    await screen.findByText('input · prompt')

    // The llm side has a reverse link with the same id, so the title picks only the tool span side.
    const requester = () => screen.queryByTitle(tr('trace.node.jumpToRequester'))
    await userEvent.click(rows()[2])
    expect(requester()).toBeNull()

    await userEvent.click(rows()[1])
    await userEvent.click(screen.getByRole('button', { name: tr('trace.node.fetchAll') }))
    await waitFor(() => expect(screen.queryByText(/본문이 잘렸습니다/)).not.toBeInTheDocument())
    await userEvent.click(rows()[2])

    expect(requester()).toHaveTextContent('call_1')
  })

  it('통째로 온 span 에는 전체 받기가 없다', async () => {
    stubTrace()
    renderView()
    await screen.findByText('input · prompt')

    expect(screen.queryByText(/본문이 잘렸습니다/)).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: tr('trace.node.fetchAll') }),
    ).not.toBeInTheDocument()
  })
})

describe('fork trial 의 trace (#446)', () => {
  const ORIGINAL_RUN = '99999999-8888-7777-6666-555555555555'
  const origin = { run_id: ORIGINAL_RUN, trial: 'hello-world__original' }
  // The original run ran a day before the fork; the server cuts it at the branch point and
  // prepends it.
  const nodes: SpanNode[] = [
    makeSpan({
      span_id: 'orig-turn',
      kind: 'turn',
      name: 'original-agent',
      start: 1000,
      end: 1030,
      inherited_from: origin,
    }),
    makeSpan({
      span_id: 'orig-llm',
      parent_span_id: 'orig-turn',
      name: 'original-model',
      start: 1001,
      end: 1020,
      usage: makeUsage({ input_tokens: 9_000, cost_usd: 9 }),
      step: { part: 0, step_id: 1 },
      input: '앞…[중간 4,990자 잘림]…끝',
      input_chars: 5_000,
      input_truncated: true,
      inherited_from: origin,
    }),
    makeSpan({ span_id: 'fork-turn', kind: 'turn', name: 'fork-agent', start: 87400, end: 87410 }),
    makeSpan({
      span_id: 'fork-llm',
      parent_span_id: 'fork-turn',
      name: 'fork-model',
      start: 87401,
      end: 87405,
      usage: makeUsage(),
      step: { part: 0, step_id: 2 },
    }),
  ]
  const inherited = nodes.filter((node) => node.inherited_from)
  const trace = { trace_id: 'fork-trace', nodes: nodes.filter((node) => !node.inherited_from) }
  const stubFork = (span?: Response) =>
    stubTrace(
      () => json(trace),
      span,
      () => json(inherited),
    )

  it('물려받은 span 을 받지 못한 fork 를 span 이 없는 실행으로 그리지 않는다', async () => {
    stubTrace(
      () => json({ trace_id: 'fork-trace', nodes: [] }),
      undefined,
      () => json({ message: '권한이 없습니다' }, 403),
    )
    renderView({ forked: true })

    expect(await screen.findByText(tr('trace.view.loadFailed'))).toBeInTheDocument()
    expect(screen.queryByText(tr('trace.view.noSpansTitle'))).not.toBeInTheDocument()
  })

  it('합계는 fork 가 직접 남긴 span 으로만 낸다', async () => {
    stubFork()
    renderView({ forked: true })
    await screen.findByText('original-model')

    const strip = screen.getByRole('region', { name: tr('trace.explorer.totals') })
    expect(strip?.textContent).toContain('2 spans')
    expect(strip?.textContent).toContain('10.00s')
    expect(strip?.textContent).toContain('$0.000861')
    expect(strip?.textContent).not.toContain('9,331')
  })

  it('물려받은 span 에 표식을 달고 fork 진입점을 내지 않는다', async () => {
    stubFork(json({ ...nodes[1], input: 'whole body', input_truncated: false }))
    renderView({ forked: true })
    await screen.findByText('original-model')

    await userEvent.click(row(/original-model/))

    expect(screen.getByText(tr('trace.explorer.inherited'))).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: tr('trace.explorer.forkHere') }),
    ).not.toBeInTheDocument()

    // The body is in the original run's trace, so fetching in full goes to that run and trial.
    await userEvent.click(screen.getByRole('button', { name: tr('trace.node.fetchAll') }))
    await waitFor(() => expect(requested().some((url) => url.includes('/trace/span'))).toBe(true))
    const body = requested().find((url) => url.includes('/trace/span'))
    expect(body).toContain(`/api/runs/${ORIGINAL_RUN}/trace/span`)
    expect(body).toContain('trial=hello-world__original')
  })

  it('지점을 fork 가 쓴 값으로 다시 보인 span 에 표식을 달고 합계에서 뺀다 (#493)', async () => {
    const point = makeSpan({
      span_id: 'fork-point::tool::0',
      kind: 'tool',
      name: 'bash',
      start: 87399,
      end: 87399.5,
      ok: null,
      input: { command: 'cat a.txt' },
      output: 'hello',
      tool_call_id: 'call-2',
      fork_point: true,
    })
    stubTrace(
      () => json({ ...trace, nodes: [point, ...trace.nodes] }),
      undefined,
      () => json(inherited),
    )
    renderView({ forked: true })
    await screen.findByText('original-model')

    const strip = screen.getByRole('region', { name: tr('trace.explorer.totals') })
    expect(strip?.textContent).toContain('2 spans')

    await userEvent.click(row(/bash/))
    expect(screen.getByText(tr('trace.explorer.forkPoint'))).toBeInTheDocument()
    expect(screen.getByText('hello')).toBeInTheDocument()
  })

  it('fork 가 지점 뒤에 더한 사용자 메시지를 그 글로 보인다 (#493)', async () => {
    const added = makeSpan({
      span_id: 'fork-point::message',
      kind: 'user',
      name: 'user message',
      start: 87399,
      end: 87399.5,
      ok: null,
      input: '다른 길로 가 봐',
      fork_point: true,
    })
    stubTrace(
      () => json({ ...trace, nodes: [added, ...trace.nodes] }),
      undefined,
      () => json(inherited),
    )
    renderView({ forked: true })
    await screen.findByText('original-model')

    await userEvent.click(row(/user message/))
    expect(screen.getByText('다른 길로 가 봐')).toBeInTheDocument()
    // Seen as an unknown kind, the contained value would expand as a raw block.
    expect(screen.queryByText('raw')).not.toBeInTheDocument()
  })

  it('fork 가 직접 남긴 span 에서는 fork 할 수 있다', async () => {
    stubFork()
    renderView({ forked: true })
    await screen.findByText('original-model')

    await userEvent.click(row(/fork-model/))

    expect(screen.queryByText(tr('trace.explorer.inherited'))).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: tr('trace.explorer.forkHere') })).toBeInTheDocument()
  })

  it('도는 fork 는 trace 만 다시 받고 물려받은 span 은 다시 받지 않는다', async () => {
    // Polling timers must be faked before rendering to be caught; time keeps flowing so lookups
    // run.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      stubFork()
      renderView({ live: true, forked: true })
      await screen.findByText('original-model')
      const count = (pattern: RegExp) => requested().filter((url) => pattern.test(url)).length

      await vi.advanceTimersByTimeAsync(30_000)

      expect(count(/\/trace\?/)).toBeGreaterThan(1)
      expect(count(/\/trace\/inherited/)).toBe(1)
      // Inherited spans remain in front of the refetched trace too.
      expect(screen.getAllByText('original-model').length).toBeGreaterThan(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('fork 가 아닌 실행은 물려받은 span 을 묻지 않는다', async () => {
    stubTrace()
    renderView({ forked: false })
    await screen.findByText('input · prompt')

    expect(requested().some((url) => url.includes('/trace/inherited'))).toBe(false)
  })

  it('fork 인지 아직 모르면 그리지 않고 기다린다', async () => {
    stubFork()
    renderView({ forked: undefined })

    await waitFor(() => expect(requested().some((url) => url.includes('/trace?'))).toBe(true))
    expect(screen.queryByText('fork-model')).not.toBeInTheDocument()
    expect(requested().some((url) => url.includes('/trace/inherited'))).toBe(false)
  })

  it('바꾼 지점 span 에는 이 fork 에서 바꾼 내용을 함께 보인다', async () => {
    const edited = inherited.map((node) =>
      node.span_id === 'orig-llm'
        ? {
            ...node,
            fork_edits: [
              {
                type: 'edit_tool_call' as const,
                tool_call_id: 'call_1',
                replacement: { function_name: 'bash', arguments: { command: 'cat a.txt' } },
              },
            ],
          }
        : node,
    )
    stubTrace(
      () => json(trace),
      undefined,
      () => json(edited),
    )
    renderView({ forked: true })
    await screen.findByText('original-model')

    await userEvent.click(row(/original-model/))

    expect(screen.getByText(tr('trace.explorer.forkEdited'))).toBeInTheDocument()
    expect(screen.getByText(tr('trace.node.callReplaced', { id: 'call_1' }))).toBeInTheDocument()
    expect(screen.getByText(/cat a\.txt/)).toBeInTheDocument()
    // The note says "the record below is before the change", so the original body section must
    // come after the changed content.
    const edit = screen.getByText(tr('trace.node.callReplaced', { id: 'call_1' }))
    const body = document.querySelector('[data-section]')
    expect(body).not.toBeNull()
    expect(edit.compareDocumentPosition(body!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('실패만 보기의 수는 fork 가 직접 남긴 실패만 센다', async () => {
    stubTrace(
      () => json(trace),
      undefined,
      () => json(inherited.map((node) => ({ ...node, ok: false }))),
    )
    renderView({ forked: true })
    await screen.findByText('original-model')

    // Even if two inherited spans failed, the fork itself has no failure.
    expect(screen.getByRole('radio', { name: /failed/ })).toBeDisabled()
    expect(row(/original-agent/)).toHaveClass('text-muted-foreground')
  })

  it('물려받은 span 을 기다리는 동안에도 fork 자신의 합계 띠는 낸다', async () => {
    stubTrace(
      () => json(trace),
      undefined,
      () => new Promise<Response>(() => {}) as unknown as Response,
    )
    renderView({ forked: true })

    const strip = await screen.findByRole('region', { name: tr('trace.explorer.totals') })
    expect(strip?.textContent).toContain('2 spans')
    expect(screen.queryByText('original-model')).not.toBeInTheDocument()
  })

  it('갓 뜬 fork 처럼 자기 span 이 없으면 합계 띠를 내지 않는다', async () => {
    stubTrace(
      () => json({ ...trace, nodes: [] }),
      undefined,
      () => json(inherited),
    )
    renderView({ live: true, forked: true })
    await screen.findByText('original-model')

    expect(
      screen.queryByRole('region', { name: tr('trace.explorer.totals') }),
    ).not.toBeInTheDocument()
  })

  it('결과 바꾸기는 바꾼 결과 글을 보인다', async () => {
    const edited = inherited.map((node) =>
      node.span_id === 'orig-llm'
        ? {
            ...node,
            fork_edits: [
              {
                type: 'edit_tool_result' as const,
                tool_call_id: null,
                replacement: 'no such file',
              },
            ],
          }
        : node,
    )
    stubTrace(
      () => json(trace),
      undefined,
      () => json(edited),
    )
    renderView({ forked: true })
    await screen.findByText('original-model')

    await userEvent.click(row(/original-model/))

    expect(
      screen.getByText(tr('trace.node.resultReplaced', { id: '(스텝 전체)' })),
    ).toBeInTheDocument()
    expect(screen.getByText('no such file')).toBeInTheDocument()
  })
})

describe('갈라 간 fork 와 나란히 보기', () => {
  const FORK_RUN = '77777777-6666-5555-4444-333333333333'
  const FORK_TRIAL = 'hello-world__fork'
  const at = (step_id: number) => ({ part: 0, step_id })
  const base = {
    harness: 'mini-swe-agent',
    model: 'litellm/example/glm-5.3-flash',
    spec: null,
    replay: null,
    failure: null,
    template_differences: null,
    created_by: 'me@example.com',
    created_at: '2026-11-01T00:00:00',
    finished_at: null,
  }
  const ROOT = {
    ...base,
    id: 'root-rollout',
    forked_from: null,
    status: 'completed',
    edit_kind: null,
    reward: 0,
    labels: { 'studio.run': RUN_ID, 'studio.trial': TRIAL, 'studio.task': 'tb/hello-world' },
  }
  const FORK = {
    ...base,
    id: 'fork-rollout',
    forked_from: { rollout_id: ROOT.id, part: 0, step_id: 2 },
    status: 'completed',
    edit_kind: null,
    reward: 1,
    labels: { 'studio.run': FORK_RUN, 'studio.trial': FORK_TRIAL, 'studio.task': 'tb/hello-world' },
  }
  const origin = { run_id: RUN_ID, trial: TRIAL }
  const step = (n: number, command: string, output: string, extra: Partial<SpanNode> = {}) => [
    makeSpan({
      span_id: `llm-${n}-${extra.inherited_from ? 'i' : 'o'}`,
      start: n * 10,
      end: n * 10 + 2,
      step: at(n),
      output: { role: 'assistant', content: `스텝 ${n} 의 생각` },
      ...extra,
    }),
    makeSpan({
      span_id: `tool-${n}-${extra.inherited_from ? 'i' : 'o'}-${output}`,
      kind: 'tool',
      name: 'bash',
      start: n * 10 + 2,
      end: n * 10 + 3,
      step: at(n),
      input: { command },
      output,
      ...extra,
    }),
  ]
  const ORIGINAL = [
    ...step(1, 'ls', 'a b'),
    ...step(2, 'cat a', 'hello'),
    ...step(3, 'pytest', '1 failed'),
  ]
  const INHERITED = [
    ...step(1, 'ls', 'a b', { inherited_from: origin }),
    ...step(2, 'cat a', 'hello', { inherited_from: origin }),
  ]
  const FORKED = [
    ...step(3, 'pytest', '3 passed'),
    makeSpan({ span_id: 'llm-4', start: 50, end: 51, step: at(4), output: '끝났다' }),
  ]

  function stubLineage(forkedNodes: SpanNode[] = FORKED, forkTraceStatus = 200) {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
        if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
        if (url.includes(`/api/runs/${RUN_ID}/rollout`)) return json(ROOT)
        if (url.endsWith(`/api/rollouts/${ROOT.id}/forks`)) return json([FORK])
        if (url.endsWith(`/api/rollouts/${FORK.id}/forks`)) return json([])
        if (url.endsWith(`/api/rollouts/${ROOT.id}`)) return json(ROOT)
        if (url.endsWith(`/api/rollouts/${FORK.id}`)) return json(FORK)
        if (url.includes(`/api/runs/${FORK_RUN}/trace/inherited`)) return json(INHERITED)
        if (url.includes(`/api/runs/${FORK_RUN}/trace`))
          return forkTraceStatus === 200
            ? json({ trace_id: 'f', nodes: forkedNodes })
            : json({ message: '권한이 없습니다' }, forkTraceStatus)
        if (url.includes(`/api/runs/${RUN_ID}/trace`))
          return json({ trace_id: 'o', nodes: ORIGINAL })
        throw new Error(`stub 되지 않은 요청: ${url}`)
      }),
    )
  }

  it('문제 화면은 원래 문제와 fork 를 분기 지점에서 갈라 나란히 놓는다', async () => {
    stubLineage()
    renderView()

    expect(
      await screen.findByText(tr('trace.forkCompare.pointStep', { step: 2 })),
    ).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: tr('trace.view.side') })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(screen.getByRole('combobox', { name: tr('trace.view.pickRight') })).toHaveTextContent(
      'fork · 스텝 2 변경 없음 · completed',
    )
    // Before the branch the records are the same, so they fold into one row.
    expect(screen.getByText(tr('trace.forkCompare.sameRecord', { steps: 1 }))).toBeInTheDocument()
    // Same command with a different result is marked on both sides and in the legend.
    expect(screen.getAllByText(tr('trace.forkCompare.diffOut'))).toHaveLength(3)
    expect(screen.getByText(tr('trace.forkCompare.replyOnly'))).toBeInTheDocument()

    await userEvent.click(screen.getByText(tr('trace.forkCompare.replyOnly')))
    expect(screen.getByText('끝났다')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: tr('trace.forkCompare.forkHere') }),
    ).toBeInTheDocument()

    await userEvent.click(screen.getByRole('radio', { name: tr('trace.view.single') }))
    expect(
      await screen.findByRole('group', { name: tr('trace.tree.spanIndex') }),
    ).toBeInTheDocument()
  })

  it('fork 의 trace 를 받지 못하면 분기 뒤 0 스텝, 스텝이 없다고 적지 않는다', async () => {
    stubLineage(FORKED, 403)
    renderView()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      trPattern('trace.forkCompare.loadFailed', { message: '' }),
    )
    expect(screen.queryByText(/분기 뒤 0 스텝/)).not.toBeInTheDocument()
    expect(screen.queryByText(tr('trace.forkCompare.noAfterSteps'))).not.toBeInTheDocument()
  })

  it('받아 둔 fork 의 trace 는 다시 읽기가 실패해도 비교를 지우지 않는다', async () => {
    stubLineage()
    const client = createQueryClient()
    render(viewOf(client))
    expect(
      await screen.findByText(tr('trace.forkCompare.pointStep', { step: 2 })),
    ).toBeInTheDocument()

    stubLineage(FORKED, 403)
    await act(() => client.refetchQueries())

    expect(screen.getByText(tr('trace.forkCompare.pointStep', { step: 2 }))).toBeInTheDocument()
    expect(
      screen.queryByText(trPattern('trace.forkCompare.loadFailed', { message: '' })),
    ).not.toBeInTheDocument()
  })

  it('연속 점수 fork 의 결과 알약은 점수 설정을 받기 전에 통과율로 먼저 그리지 않는다', async () => {
    stubLineage()
    const lineage = globalThis.fetch
    let answer: () => void = () => {}
    const scored = new Promise<void>((resolve) => (answer = resolve))
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
        const id = [RUN_ID, FORK_RUN].find((run) => url.endsWith(`/api/runs/${run}`))
        if (id) {
          await scored
          return json({ id, scoring: REVIEWBENCH })
        }
        return lineage(input)
      }),
    )
    renderView()

    expect(
      await screen.findByText(tr('trace.forkCompare.pointStep', { step: 2 })),
    ).toBeInTheDocument()
    expect(screen.queryByText('failed')).not.toBeInTheDocument()
    expect(screen.queryByText('resolved')).not.toBeInTheDocument()

    answer()
    expect(await screen.findByText('reward 0.0')).toBeInTheDocument()
    expect(screen.getByText('reward 100.0')).toBeInTheDocument()
  })

  it('fork 화면은 원래 문제를 왼쪽에 두고 물려받은 스텝을 fork 할 수 없게 둔다', async () => {
    stubLineage()
    render(
      <QueryClientProvider client={createQueryClient()}>
        <TraceView runId={FORK_RUN} trial={FORK_TRIAL} live={false} forked rolloutId={FORK.id} />
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText(tr('trace.forkCompare.pointStep', { step: 2 })),
    ).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: tr('trace.view.pickLeft') })).toHaveTextContent(
      tr('trace.view.original'),
    )
    expect(
      screen.getAllByText(tr('trace.view.thisFork', { label: '스텝 2 변경 없음' })),
    ).toHaveLength(2)

    const points = screen.getAllByText(tr('trace.forkCompare.point'))
    await userEvent.click(points[0])
    // The branch point step is a record the fork inherited, so it is not forked again there.
    expect(screen.getAllByText(tr('trace.explorer.inherited')).length).toBeGreaterThan(0)
    expect(screen.getAllByRole('button', { name: tr('trace.forkCompare.forkHere') })).toHaveLength(
      1,
    )
  })

  it('끝난 trial 의 결과 모를 응답은 기다리는 중이 아니라 응답 글과 fork 버튼으로 보인다', async () => {
    stubLineage(FORKED.map((node) => (node.span_id === 'llm-4' ? { ...node, ok: null } : node)))
    renderView()
    await screen.findByText(tr('trace.forkCompare.pointStep', { step: 2 }))

    await userEvent.click(screen.getByText(tr('trace.forkCompare.replyOnly')))

    expect(screen.queryByText(tr('trace.forkCompare.replyWaiting'))).not.toBeInTheDocument()
    expect(screen.queryByText(tr('trace.forkCompare.waitingReply'))).not.toBeInTheDocument()
    expect(screen.getByText('끝났다')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: tr('trace.forkCompare.forkHere') }),
    ).toBeInTheDocument()
  })

  it('바꾸기 블록은 그 바꾸기를 한 fork 로 가는 링크를 단다', async () => {
    const edited = ORIGINAL.map((node) =>
      node.span_id === 'llm-2-o'
        ? {
            ...node,
            fork_edits: [
              {
                type: 'edit_tool_call' as const,
                tool_call_id: 'call_2',
                replacement: { function_name: 'bash', arguments: { command: 'cat b' } },
              },
            ],
          }
        : node,
    )
    const withEdit = {
      ...FORK,
      edit_kind: 'edit_tool_call',
      spec: { edits: [{ type: 'edit_tool_call', tool_call_id: 'call_2' }] },
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
        if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
        if (url.includes(`/api/runs/${RUN_ID}/rollout`)) return json(ROOT)
        if (url.endsWith(`/api/rollouts/${ROOT.id}/forks`)) return json([withEdit])
        if (url.endsWith(`/api/rollouts/${FORK.id}/forks`)) return json([])
        if (url.endsWith(`/api/rollouts/${ROOT.id}`)) return json(ROOT)
        if (url.includes(`/api/runs/${FORK_RUN}/trace/inherited`)) return json(INHERITED)
        if (url.includes(`/api/runs/${FORK_RUN}/trace`))
          return json({ trace_id: 'f', nodes: FORKED })
        if (url.includes(`/api/runs/${RUN_ID}/trace`)) return json({ trace_id: 'o', nodes: edited })
        throw new Error(`stub 되지 않은 요청: ${url}`)
      }),
    )
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter>
          <TraceView
            runId={RUN_ID}
            trial={TRIAL}
            live={false}
            forked={false}
            place={{ experiment_id: 'exp-1', variant_id: 'var-1' }}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await userEvent.click(await screen.findByRole('radio', { name: tr('trace.view.single') }))
    // The second llm is step 2.
    await userEvent.click(rows().filter((button) => /llm/.test(button.textContent ?? ''))[1])

    const link = await screen.findByRole('link', { name: 'Tool 호출 fork' })
    expect(link.getAttribute('href')).toContain(FORK_RUN)
    expect(screen.getByText(tr('trace.node.callReplaced', { id: 'call_2' }))).toBeInTheDocument()
  })
})

describe('모델 호출 상세 (#270)', () => {
  /** A trace with only llm00001's attrs changed; the first screen does not pick that call, so
   * its row is pressed to open it. */
  function withAttrs(attrs: Record<string, unknown> | null, spanId = 'llm00001') {
    return {
      ...TRACE,
      nodes: TRACE_NODES.map((node) => (node.span_id === spanId ? { ...node, attrs } : node)),
    }
  }

  async function openFirstLlm() {
    renderView()
    await screen.findByText('input · prompt')
    await userEvent.click(row(/llm.*kimi-k2.*4\.69s/))
    return screen.findByRole('group', { name: 'tools sent' })
  }

  it('보낸 tool 의 네 상태(이름 목록, 빈 목록, 프롬프트 형식, 미수집)를 서로 다른 글자로 보인다', async () => {
    const fixtures: [Record<string, unknown> | null, string][] = [
      [{ request_tool_format: 'native', request_tools: ['bash', 'read'] }, 'nativebashread'],
      [
        { request_tool_format: 'native', request_tools: [] },
        `native[]${tr('trace.callDetail.noTools')}`,
      ],
      [{ request_tool_format: 'text' }, 'prompt'],
      [null, tr('trace.callDetail.notCollected')],
    ]
    const shown: string[] = []
    for (const [attrs] of fixtures) {
      stubTrace(json(withAttrs(attrs)))
      const { unmount } = renderView()
      await screen.findByText('input · prompt')
      await userEvent.click(row(/llm.*kimi-k2.*4\.69s/))
      shown.push((await screen.findByRole('group', { name: 'tools sent' })).textContent ?? '')
      unmount()
    }
    fixtures.forEach(([, text], index) => expect(shown[index]).toContain(text))
    // "there was no tool" and "unknown" must not look the same.
    expect(new Set(shown).size).toBe(fixtures.length)
    expect(shown[3]).not.toContain('native')
  })

  it('종료 사유가 length 인 호출에만 length 표시를 붙인다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'llm00001'
            ? { ...node, attrs: { finish_reason: 'length' } }
            : node.kind === 'llm'
              ? { ...node, attrs: { finish_reason: 'tool_calls' } }
              : node,
        ),
      }),
    )
    renderView()
    await screen.findByText('input · prompt')

    const cut = row(/llm.*kimi-k2.*4\.69s/)
    expect(cut.className).toContain('text-warn')
    expect(
      rows()
        // Turn rows also show the llm call count after the name; only rows whose kind chip is llm
        // are picked.
        .filter((button) => /^llm/.test(button.textContent ?? '') && button !== cut)
        .every((button) => !button.className.includes('text-warn')),
    ).toBe(true)
    // The timeline legend also counts only truncated calls.
    await openTimeline()
    expect(screen.getByText('length 1')).toBeInTheDocument()

    await userEvent.click(cut)
    expect(await screen.findByText('length')).toBeInTheDocument()
    // Attached separately from success; a truncated call still got a response.
    expect(screen.getByText('ok')).toBeInTheDocument()

    await userEvent.click(row(/llm.*kimi-k2.*1\.21s/))
    await screen.findByText('이전 호출에서 이어진 메시지 2개')
    expect(screen.queryByText('length')).toBeNull()
  })

  it('type: hook span 을 트리에 hook 행으로 그리고 이름은 hook 이름만 적는다', async () => {
    const hook = makeSpan({
      span_id: 'hook0001',
      parent_span_id: 'turn0001',
      kind: 'hook',
      name: 'after_tool truncate-output',
      start: TRACE_NODES[2].end + 0.0001,
      end: TRACE_NODES[2].end + 0.0005,
      attrs: {
        point: 'after_tool',
        hook: 'truncate-output',
        extension: 'repo',
        call_id: 'call_1',
        outcome: 'changed',
      },
    })
    stubTrace(json({ ...TRACE, nodes: [...TRACE_NODES, hook] }))
    renderView()
    await screen.findByText('input · prompt')

    const hookRow = row(/^hook/)
    expect(hookRow).toHaveTextContent('truncate-output')
    expect(hookRow).not.toHaveTextContent('after_tool')
    expect(hookRow).toHaveTextContent('changed')
    expect(hookRow).toHaveTextContent('0.4ms')
    await openTimeline()
    expect(screen.getByText('hook 1')).toBeInTheDocument()

    // The detail is all attrs; pressing the target call goes to the tool span the hook wraps.
    await userEvent.click(hookRow)
    expect(await screen.findByText('after_tool')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'tool write_file' }))
    expect(await screen.findByText('input · arguments')).toBeInTheDocument()
  })

  it('span 상세 머리는 Start 와 Cache read 를 칸 대신 Duration 과 Input tokens 의 보조 줄로 둔다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.map((node) =>
          node.span_id === 'llm00001'
            ? { ...node, usage: makeUsage({ input_tokens: 2500, cached_tokens: 1400 }) }
            : node,
        ),
      }),
    )
    const tools = await openFirstLlm()
    const head = tools.parentElement!.querySelector('[data-slot="statistic"]') as HTMLElement
    const labels = [...head.querySelectorAll('dt')].map((one) => one.textContent)
    expect(labels).toEqual(['Duration', 'Input tokens', 'Output tokens', 'Cost'])
    expect(head).toHaveTextContent('start +1ms')
    expect(head).toHaveTextContent('cache read 1,400 (56%)')
  })
})

describe('turn 시간 (#835)', () => {
  it('Timeline 은 접혀 있고 머리 줄에 합계가 남는다', async () => {
    stubTrace(json(TRACE))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    const strip = screen.getByRole('region', { name: tr('trace.explorer.totals') })
    expect(within(strip).getByRole('button', { name: 'Timeline' })).toHaveAttribute(
      'aria-expanded',
      'false',
    )
    expect(strip).toHaveTextContent('8 spans')
  })

  it('Metrics 는 turn 마다 한 줄이고 줄을 누르면 그 turn 을 고른다', async () => {
    stubTrace(json(TRACE))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    const body = within(table).getAllByRole('row').slice(1, -1)
    expect(body).toHaveLength(2)
    expect(body[0]).toHaveTextContent('llm 2 · tool 1')
    expect(within(table).getAllByRole('row').at(-1)).toHaveTextContent('Total')

    await userEvent.click(body[1])
    expect(body[1]).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('button', { name: /Time breakdown/ })).toBeInTheDocument()
  })

  it('scrollIntoView 가 Promise 를 돌려줘도 Metrics 에서 줄을 바꾸고 Tree 로 돌아갈 수 있다', async () => {
    // scrollIntoView may return a Promise.
    const scroll = vi
      .spyOn(Element.prototype, 'scrollIntoView')
      .mockReturnValue(Promise.resolve() as never)
    try {
      stubTrace(json(TRACE))
      renderView()
      await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

      await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
      const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
      await userEvent.click(within(table).getAllByRole('row')[2])
      await userEvent.click(screen.getByRole('radio', { name: 'Tree' }))

      expect(screen.getByRole('group', { name: tr('trace.tree.spanIndex') })).toBeInTheDocument()
    } finally {
      scroll.mockRestore()
    }
  })

  it('Metrics 에서 ↑↓ 는 표에 보이는 순서대로 turn 줄을 옮긴다', async () => {
    stubTrace(json(TRACE))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    await userEvent.click(within(table).getByRole('button', { name: /Duration/ }))
    const body = () => within(table).getAllByRole('row').slice(1, -1)
    await userEvent.click(body()[0])

    await userEvent.keyboard('{ArrowDown}')
    expect(body()[1]).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('button', { name: /Time breakdown/ })).toBeInTheDocument()

    await userEvent.keyboard('{ArrowDown}')
    expect(body()[1]).toHaveAttribute('aria-selected', 'true')
    await userEvent.keyboard('{ArrowUp}')
    expect(body()[0]).toHaveAttribute('aria-selected', 'true')
  })

  it('비용 기록이 하나도 없으면 Total 비용에 ≥ 를 붙이지 않는다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: [
          makeSpan({ span_id: 't1', kind: 'turn', name: 'turn 1', start: 0, end: 4 }),
          makeSpan({
            span_id: 'a',
            parent_span_id: 't1',
            start: 1,
            end: 2,
            usage: makeUsage({ cost_usd: null }),
          }),
        ],
      }),
    )
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const total = within(screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') }))
      .getAllByRole('row')
      .at(-1)!
    const cells = within(total).getAllByRole('cell')
    expect(cells.at(-1)).toHaveTextContent(/^—$/)
  })

  it('도는 실행에서 아직 끝나지 않은 turn 과 호출은 소요 시간 대신 … 를 보인다', async () => {
    stubTrace(
      json({
        ...TRACE,
        nodes: [
          makeSpan({ span_id: 't1', kind: 'turn', name: 'turn 1', start: 0, end: 0, ok: null }),
          makeSpan({ span_id: 'done', parent_span_id: 't1', start: 0, end: 0, usage: makeUsage() }),
          makeSpan({ span_id: 'now', parent_span_id: 't1', start: 0, end: 0, ok: null }),
        ],
      }),
    )
    renderView({ live: true, span: 't1' })
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const row = within(
      screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') }),
    ).getAllByRole('row')[1]
    expect(row).toHaveTextContent('…')

    await userEvent.click(screen.getByRole('button', { name: /Time breakdown/ }))
    const calls = screen.getByText('Calls in this turn').closest('.grid') as HTMLElement
    const lines = within(calls).getAllByRole('button', { name: /model call/ })
    expect(lines.filter((line) => line.textContent?.endsWith('…'))).toHaveLength(1)
  })

  it('turn 상세의 호출 수는 step 을 거친 호출까지 센다', async () => {
    stubTrace(json(STEP_TRACE))
    renderView({ span: 'turn0001' })
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    const llms = STEP_TRACE_NODES.filter((node) => node.kind === 'llm').length
    expect(screen.getByText('llm calls').parentElement).toHaveTextContent(String(llms))
    expect(llms).toBeGreaterThan(0)
  })

  it('turn 이 없는 trace 의 Metrics 는 빈 표 대신 안내를 둔다', async () => {
    stubTrace(json({ ...TRACE, nodes: [makeSpan({ span_id: 'llm1', usage: makeUsage() })] }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    expect(
      screen.queryByRole('table', { name: tr('trace.turnTime.tableLabel') }),
    ).not.toBeInTheDocument()
    expect(screen.getByText(trPattern('trace.turnTime.noTurns'))).toBeInTheDocument()
  })

  it('turn 아래 step 이 있으면 Metrics 는 step 마다 한 줄이다', async () => {
    stubTrace(json(STEP_TRACE))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    const steps = STEP_TRACE_NODES.filter((node) => node.kind === 'step')
    const body = () => within(table).getAllByRole('row').slice(1, -1)
    expect(body()).toHaveLength(steps.length)
    expect(within(table).getByRole('button', { name: /^Step/ })).toBeInTheDocument()
    expect(body()[0]).toHaveTextContent('step 1')
    expect(screen.getByText(`${steps.length} steps`)).toBeInTheDocument()
    // Total is the turn value, not the sum of step rows; it includes idle time between steps.
    const turn = STEP_TRACE_NODES.find((node) => node.kind === 'turn')!
    const total = within(table).getAllByRole('row').at(-1)!
    expect(within(total).getAllByRole('cell')[1]).toHaveTextContent(seconds(turn.end - turn.start))

    await userEvent.click(body()[1])
    expect(body()[1]).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('button', { name: /Time breakdown/ })).toBeInTheDocument()
    await userEvent.keyboard('{ArrowUp}')
    expect(body()[0]).toHaveAttribute('aria-selected', 'true')
    await userEvent.keyboard('{ArrowDown}')
    expect(body()[1]).toHaveAttribute('aria-selected', 'true')
  })

  it('하위 에이전트를 부른 step 줄에 그 수를 붙인다', async () => {
    const tool = STEP_TRACE_NODES.find((node) => node.span_id === 'tool0001')!
    const sub = makeSpan({
      span_id: 'subturn1',
      parent_span_id: 'tool0001',
      kind: 'turn',
      name: 'helper',
      start: tool.start + 0.0002,
      end: tool.end - 0.0002,
    })
    const subLlm = makeSpan({
      span_id: 'subllm01',
      parent_span_id: 'subturn1',
      start: tool.start + 0.0003,
      end: tool.end - 0.0003,
      usage: makeUsage(),
    })
    stubTrace(json({ ...STEP_TRACE, nodes: [...STEP_TRACE_NODES, sub, subLlm] }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    const [first, second] = within(table).getAllByRole('row').slice(1, -1)
    expect(first).toHaveTextContent('llm 2 · tool 1 · subagent 1')
    expect(second).not.toHaveTextContent('subagent')
    // With one root turn, no turn name is added even when there are sub-turns.
    expect(first).not.toHaveTextContent('coding-agent')
  })

  it('루트 turn 이 둘이면 step 줄에 그 turn 이름을 붙인다', async () => {
    const last = STEP_TRACE_NODES.find((node) => node.span_id === 'turn0001')!
    const at = { start: last.end + 1, end: last.end + 2 }
    const more = [
      makeSpan({ span_id: 'turn0002', kind: 'turn', name: 'review-agent', ...at }),
      makeSpan({
        span_id: 'step0003',
        parent_span_id: 'turn0002',
        kind: 'step',
        name: 'step 1',
        ...at,
      }),
      makeSpan({ span_id: 'llm00003', parent_span_id: 'step0003', ...at, usage: makeUsage() }),
    ]
    stubTrace(json({ ...STEP_TRACE, nodes: [...STEP_TRACE_NODES, ...more] }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    const body = within(table).getAllByRole('row').slice(1, -1)
    expect(body[0]).toHaveTextContent('coding-agent · llm')
    expect(body.at(-1)).toHaveTextContent('review-agent · llm')
  })

  it('이름 없는 루트 turn 의 step 줄에는 turn 순번을 붙인다', async () => {
    const first = STEP_TRACE_NODES.find((node) => node.span_id === 'turn0001')!
    const at = { start: first.end + 1, end: first.end + 2 }
    const nodes = [
      ...STEP_TRACE_NODES.map((node) => (node === first ? { ...node, name: '' } : node)),
      makeSpan({ span_id: 'turn0002', kind: 'turn', name: '', ...at }),
      makeSpan({
        span_id: 'step0003',
        parent_span_id: 'turn0002',
        kind: 'step',
        name: 'step 1',
        ...at,
      }),
      makeSpan({ span_id: 'llm00003', parent_span_id: 'step0003', ...at, usage: makeUsage() }),
    ]
    stubTrace(json({ ...STEP_TRACE, nodes }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    const body = within(table).getAllByRole('row').slice(1, -1)
    expect(body[0]).toHaveTextContent('turn 1 · llm')
    expect(body.at(-1)).toHaveTextContent('turn 2 · llm')
  })

  it('하위 에이전트 수는 여럿과 그 안의 하위까지 센다', async () => {
    const tool = STEP_TRACE_NODES.find((node) => node.span_id === 'tool0001')!
    const at = { start: tool.start + 0.0002, end: tool.end - 0.0002 }
    const subs = [
      makeSpan({ span_id: 'subturn1', parent_span_id: 'tool0001', kind: 'turn', ...at }),
      makeSpan({ span_id: 'subturn2', parent_span_id: 'tool0001', kind: 'turn', ...at }),
      makeSpan({ span_id: 'subtool1', parent_span_id: 'subturn2', kind: 'tool', ...at }),
      makeSpan({ span_id: 'subturn3', parent_span_id: 'subtool1', kind: 'turn', ...at }),
    ]
    stubTrace(json({ ...STEP_TRACE, nodes: [...STEP_TRACE_NODES, ...subs] }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    expect(within(table).getAllByRole('row')[1]).toHaveTextContent('subagent 3')
  })

  it('섞인 표에서 이름 없는 turn 줄은 turn 순번으로 적는다', async () => {
    const plain = { ...TRACE_NODES.filter((node) => node.kind === 'turn').at(-1)!, name: '' }
    stubTrace(json({ ...STEP_TRACE, nodes: [...STEP_TRACE_NODES, plain] }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    const last = within(table).getAllByRole('row').slice(1, -1).at(-1)!
    expect(last).toHaveTextContent(/^turn 2/)
  })

  it('step 없는 turn 이 섞이면 그 turn 은 한 줄로 남는다', async () => {
    const plain = TRACE_NODES.filter((node) => node.kind === 'turn').at(-1)!
    stubTrace(json({ ...STEP_TRACE, nodes: [...STEP_TRACE_NODES, plain] }))
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    const table = screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })
    const body = within(table).getAllByRole('row').slice(1, -1)
    const steps = STEP_TRACE_NODES.filter((node) => node.kind === 'step')
    expect(body).toHaveLength(steps.length + 1)
    expect(body.at(-1)).toHaveTextContent(plain.name)

    await userEvent.click(body.at(-1)!)
    expect(body.at(-1)).toHaveAttribute('aria-selected', 'true')
    await userEvent.keyboard('{ArrowUp}')
    expect(body.at(-2)).toHaveAttribute('aria-selected', 'true')
  })

  it('줄이 하나인 Metrics 의 개수는 단수로 적는다', async () => {
    const [turn] = TRACE_NODES.filter((node) => node.kind === 'turn')
    stubTrace(
      json({
        ...TRACE,
        nodes: TRACE_NODES.filter(
          (node) => node.span_id === turn.span_id || node.parent_span_id === turn.span_id,
        ),
      }),
    )
    renderView()
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    expect(screen.getByText(/spans · 1 turn$/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('radio', { name: 'Metrics' }))
    expect(screen.getByText('1 turn')).toBeInTheDocument()
    expect(
      within(screen.getByRole('table', { name: tr('trace.turnTime.tableLabel') })).getByRole(
        'button',
        {
          name: /^Turn/,
        },
      ),
    ).toBeInTheDocument()
  })

  it('turn 의 Time breakdown 을 펴면 그 turn 의 호출이 한 줄씩 놓인다', async () => {
    stubTrace(json(TRACE))
    renderView({ span: 'turn0002' })
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    await userEvent.click(screen.getByRole('button', { name: /Time breakdown/ }))
    expect(screen.getByText('Calls in this turn')).toBeInTheDocument()
    const calls = screen.getByText('Calls in this turn').closest('.grid') as HTMLElement
    expect(within(calls).getAllByText('model call')).toHaveLength(2)
    expect(within(calls).getByText('write_file')).toBeInTheDocument()
  })

  it('step 이 끝난 뒤까지 이어지는 호출도 Time breakdown 막대는 step 칸 안에 그린다', async () => {
    // ATIF step 은 다음 step 의 첫 호출에서 잘려 tool 이 step 끝을 넘는다 (#1817).
    stubTrace(
      json({
        ...TRACE,
        nodes: [
          makeSpan({ span_id: 't1', kind: 'turn', name: 'turn 1', start: 0, end: 4 }),
          makeSpan({ span_id: 's1', parent_span_id: 't1', kind: 'step', start: 0, end: 2 }),
          makeSpan({ span_id: 'l1', parent_span_id: 's1', start: 0, end: 1.5 }),
          makeSpan({
            span_id: 'a1',
            parent_span_id: 's1',
            kind: 'tool',
            name: 'bash',
            start: 1.6,
            end: 3,
          }),
          makeSpan({
            span_id: 'b1',
            parent_span_id: 's1',
            kind: 'tool',
            name: 'bash',
            start: 2.5,
            end: 3,
          }),
          makeSpan({ span_id: 's2', parent_span_id: 't1', kind: 'step', start: 2, end: 4 }),
          makeSpan({ span_id: 'l2', parent_span_id: 's2', start: 2, end: 4 }),
        ],
      }),
    )
    renderView({ span: 's1' })

    await userEvent.click(await screen.findByRole('button', { name: /Time breakdown/ }))
    const calls = screen.getByText('Calls in this step').closest('.grid') as HTMLElement
    const bars = [...calls.querySelectorAll<HTMLElement>('[style*="left"]')]
    // b1(2.5~3초)은 step 밖에서만 돌아 줄만 남고 막대가 없다.
    expect(within(calls).getAllByText('bash')).toHaveLength(2)
    expect(bars).toHaveLength(2)
    // a1(1.6~3초)은 step 끝(2초)에서 잘린다.
    expect(parseFloat(bars[1].style.left)).toBe(80)
    expect(parseFloat(bars[1].style.width)).toBe(20)
    for (const bar of bars) {
      const left = parseFloat(bar.style.left)
      expect(left).toBeGreaterThanOrEqual(0)
      expect(left + parseFloat(bar.style.width)).toBeLessThanOrEqual(100)
      // 좁은 칸에서 최소 폭(3px)이 넘치는 몫도 칸이 잘라 낸다.
      expect(bar.parentElement).toHaveClass('overflow-hidden')
    }
  })

  it('실패한 span 이 없는 failed 문제는 테스트 실패를 먼저 알린다', async () => {
    stubTrace(json(TRACE))
    render(
      <MemoryRouter>
        {viewOf(createQueryClient(), { testsFailed: { count: 3, overviewTo: '/overview' } })}
      </MemoryRouter>,
    )
    await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    expect(
      screen.getByText(trPattern('trace.explorer.testsFailed', { count: 3 })),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Overview' })).toHaveAttribute('href', '/overview')
  })
})
