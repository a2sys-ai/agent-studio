import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Rollout, RolloutStep } from '@/api/queries/rollouts'
import type { SpanTrace } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { TraceView } from '@/routes/trace/TraceView'
import { SIGNED_IN_ME } from '@/test/setup'
import { makeSpan } from '@/test/trace'
import { tr, trPattern } from '@/test/tr'

const RUN_ID = '11111111-2222-3333-4444-555555555555'
const TRIAL = 'fix-git__abc1234'
const STEP = { part: 0, step_id: 7 }

/** One turn with step 7's llm and tool, both carrying the step slot. */
const TRACE: SpanTrace = {
  trace_id: 'aaaa',
  nodes: [
    makeSpan({ span_id: 'turn0001', kind: 'turn', name: 'mini-swe-agent', start: 0, end: 3 }),
    makeSpan({
      span_id: 'llm00007',
      parent_span_id: 'turn0001',
      name: 'glm-5.3-flash',
      start: 0,
      end: 1,
      output: 'run the tests',
      step: STEP,
    }),
    makeSpan({
      span_id: 'tool0007',
      parent_span_id: 'turn0001',
      kind: 'tool',
      name: 'bash',
      start: 1,
      end: 2,
      tool_call_id: 'call_1',
      step: STEP,
    }),
  ],
}

const ROLLOUT: Rollout = {
  id: 'rrrrrrrr-0000-4000-8000-000000000001',
  forked_from: null,
  harness: 'mini-swe-agent',
  model: 'litellm/example/glm-5.3-flash',
  status: 'completed',
  edit_kind: null,
  spec: null,
  replay: null,
  failure: null,
  template_differences: null,
  reward: 0,
  labels: { 'studio.run': RUN_ID, 'studio.trial': TRIAL, 'studio.task': 'tb/fix-git' },
  created_by: 'me@example.com',
  created_at: '2026-10-09T00:00:00',
  finished_at: null,
}

const ROLLOUT_STEP: RolloutStep = {
  ...STEP,
  source: 'agent',
  message: 'run the tests',
  tool_calls: [{ tool_call_id: 'call_1', function_name: 'bash', arguments: { command: 'pytest' } }],
  results: [{ call_id: 'call_1', content: '1 failed' }],
  copied: false,
}

/** Models the original model's provider (`litellm`) can choose. */
const MODELS = [
  { id: 'example/glm-5.3-flash', prompt_usd_per_million: null, completion_usd_per_million: null },
  { id: 'example/qwen-3.5-coder', prompt_usd_per_million: null, completion_usd_per_million: null },
  { id: 'z-ai/glm-5.2', prompt_usd_per_million: 0.006, completion_usd_per_million: 6.8 },
]

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

type Sent = { method: string; url: string; body: unknown; key: string | null }

function stubApi() {
  const sent: Sent[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      const url = request.url
      const body =
        request.method === 'GET'
          ? null
          : await request
              .clone()
              .json()
              .catch(() => null)
      sent.push({ method: request.method, url, body, key: request.headers.get('idempotency-key') })
      if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
      if (url.includes('/trace/inherited')) return json([])
      if (url.includes('/trace')) return json(TRACE)
      if (url.includes(`/api/runs/${RUN_ID}/rollout`)) return json(ROLLOUT)
      if (url.includes('/steps/0/7')) return json(ROLLOUT_STEP)
      if (url.includes('/api/models')) return json(MODELS)
      // No forks yet; the Trace opens as a span tree without the side-by-side view.
      if (request.method === 'GET' && url.endsWith('/forks')) return json([])
      if (url.endsWith(`/api/rollouts/${ROLLOUT.id}/forks`)) {
        return json(
          { ...ROLLOUT, id: 'child', status: 'queued', labels: { 'studio.run': 'fork-run' } },
          201,
        )
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${url}`)
    }),
  )
  return sent
}

function renderView(live = false, place?: { experiment_id: string; variant_id: string }) {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <TraceView
          runId={RUN_ID}
          trial={TRIAL}
          live={live}
          collectsTrace
          runtime="mini-swe-agent"
          forked
          place={place}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function openLlmStep() {
  const index = await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })
  const llm = within(index)
    .getAllByRole('button')
    .find((button) => /glm-5\.3-flash/.test(button.textContent ?? ''))
  if (!llm) throw new Error('색인에 llm 행이 없다')
  await userEvent.click(llm)
}

describe('ForkDialog', () => {
  let sent: Sent[]
  beforeEach(() => {
    sent = stubApi()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('스텝에서 tool 결과를 바꿔 fork 를 하나 낸다', async () => {
    const user = userEvent.setup()
    renderView()
    await openLlmStep()

    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')
    // Opening registers the trial as a rollout (once) and reads that step of the record.
    await user.click(
      await within(dialog).findByRole('radio', { name: tr('fork.format.choiceTool') }),
    )
    // Both fields start with the original call and result; starting empty would make the user
    // copy the original values over.
    expect(
      within(dialog).getByRole('textbox', { name: tr('fork.dialog.callArguments') }),
    ).toHaveValue(JSON.stringify({ command: 'pytest' }, null, 2))
    const replacement = within(dialog).getByRole('textbox', { name: tr('fork.dialog.result') })
    expect(replacement).toHaveValue('1 failed')
    await user.clear(replacement)
    await user.type(replacement, '3 passed')
    await user.click(within(dialog).getByRole('button', { name: tr('fork.dialog.submit') }))

    expect(await within(dialog).findByText(trPattern('fork.dialog.created'))).toBeInTheDocument()
    const registered = sent.filter((one) => one.method === 'POST' && one.url.includes('/rollout?'))
    expect(registered).toHaveLength(1)
    const [fork] = sent.filter((one) => one.method === 'POST' && one.url.endsWith('/forks'))
    expect(fork.key).toBeTruthy()
    expect(fork.body).toEqual({
      forked_from: STEP,
      edits: [{ type: 'edit_tool_result', tool_call_id: 'call_1', replacement: '3 passed' }],
      overrides: { model: null, agent: null },
      replay: { strict: false },
    })
    expect(
      within(dialog).getByRole('link', { name: tr('fork.dialog.openForkRun') }),
    ).toHaveAttribute('href', '/runs/fork-run')
    // The trace behind the drawer is not fetched again; that lookup reads the whole trace file
    // from GCS.
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(sent.filter((one) => one.url.includes('/trace?'))).toHaveLength(1)
    // Inherited spans also read all ancestor trace files; opening the drawer and submitting does
    // not fetch them again.
    expect(sent.filter((one) => one.url.includes('/trace/inherited'))).toHaveLength(1)
  })

  /**
   * Return 503 for the first fork request only; the screen cannot know whether it reached the
   * server.
   */
  function failFirstFork() {
    let attempts = 0
    const stubbed = vi.mocked(fetch)
    const original = stubbed.getMockImplementation()
    stubbed.mockImplementation(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      if (request.method === 'POST' && request.url.endsWith('/forks') && attempts++ === 0) {
        sent.push({
          method: 'POST',
          url: request.url,
          body: null,
          key: request.headers.get('idempotency-key'),
        })
        return json({ code: 'internal_error', message: '잠시 뒤 다시', request_id: 'x' }, 503)
      }
      return original!(input)
    })
  }

  async function forkKeys() {
    const dialog = screen.getByRole('dialog')
    await within(dialog).findByText(trPattern('fork.dialog.created'))
    const keys = sent
      .filter((one) => one.method === 'POST' && one.url.endsWith('/forks'))
      .map((one) => one.key)
    expect(keys).toHaveLength(2)
    expect(keys[0]).toBeTruthy()
    return keys
  }

  it('user, system span 은 스텝 자리를 실어도 fork 버튼이 없다', async () => {
    // ATIF user and system steps (#1849). A fork point follows a model call, so these steps are
    // not a place to branch from.
    const messages = [
      makeSpan({
        span_id: 'user0006',
        parent_span_id: 'turn0001',
        kind: 'user',
        name: 'step 6',
        input: 'fix the tests',
        step: { part: 0, step_id: 6 },
      }),
      makeSpan({
        span_id: 'syst0005',
        parent_span_id: 'turn0001',
        kind: 'system',
        name: 'step 5',
        input: 'You are a coding agent.',
        step: { part: 0, step_id: 5 },
      }),
    ]
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
      if (url.includes('/trace/inherited')) return json([])
      if (url.includes('/trace')) return json({ ...TRACE, nodes: [...TRACE.nodes, ...messages] })
      if (url.includes(`/api/runs/${RUN_ID}/rollout`)) return json(ROLLOUT)
      if (url.endsWith('/forks')) return json([])
      throw new Error(`stub 되지 않은 요청: ${url}`)
    })
    const user = userEvent.setup()
    renderView()
    const index = await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })

    for (const text of ['fix the tests', 'You are a coding agent.']) {
      const row = within(index)
        .getAllByRole('button')
        .find((button) => button.title.startsWith(text.startsWith('fix') ? 'user' : 'system'))
      if (!row) throw new Error('색인에 user, system 행이 없다')
      await user.click(row)
      expect(await screen.findByText(text)).toBeInTheDocument()
      expect(
        screen.queryByRole('button', { name: tr('trace.explorer.forkHere') }),
      ).not.toBeInTheDocument()
    }
  })

  it('서랍을 닫았다 다시 열어도 스텝을 다시 받지 않는다', async () => {
    // The server reads the whole trajectory from GCS per lookup, and the record does not change.
    vi.useFakeTimers({ toFake: ['Date'] })
    const user = userEvent.setup()
    renderView()
    await openLlmStep()

    for (let open = 0; open < 2; open++) {
      // Reopen after the default staleTime (30 seconds).
      if (open > 0) vi.setSystemTime(Date.now() + 60_000)
      await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
      const dialog = await screen.findByRole('dialog')
      await within(dialog).findByRole('radio', { name: tr('fork.format.choiceTool') })
      await user.click(within(dialog).getByRole('button', { name: tr('fork.dialog.cancel') }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    }

    expect(sent.filter((one) => one.url.includes('/steps/0/7'))).toHaveLength(1)
  })

  it('응답을 못 받아 다시 내도 같은 idempotency key 로 낸다', async () => {
    // Only the same key makes the server keep a single fork.
    failFirstFork()
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')

    await user.click(await within(dialog).findByRole('button', { name: tr('fork.dialog.submit') }))
    await within(dialog).findByText('잠시 뒤 다시')
    await user.click(within(dialog).getByRole('button', { name: tr('fork.dialog.submit') }))

    const keys = await forkKeys()
    expect(keys[1]).toBe(keys[0])
  })

  it('바꾸기를 고쳐 다시 내면 새 idempotency key 로 낸다', async () => {
    // A different change with the same key is rejected by the server with 422
    // (`idempotency_key_reused`).
    failFirstFork()
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')

    await user.click(await within(dialog).findByRole('button', { name: tr('fork.dialog.submit') }))
    await within(dialog).findByText('잠시 뒤 다시')
    await user.click(within(dialog).getByRole('radio', { name: tr('fork.format.choiceTool') }))
    await user.type(within(dialog).getByRole('textbox', { name: tr('fork.dialog.result') }), '!')
    await user.click(within(dialog).getByRole('button', { name: tr('fork.dialog.submit') }))

    const keys = await forkKeys()
    expect(keys[1]).not.toBe(keys[0])
  })

  it('모델 칸은 원래 모델의 provider 목록에서 고르고, 고른 모델로 fork 를 낸다', async () => {
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')

    const model = await within(dialog).findByRole('combobox')
    expect(model).toHaveAttribute('placeholder', `원래 모델 (${ROLLOUT.model})`)
    // As a design system Input, the placeholder is colored muted-foreground.
    expect(model).toHaveAttribute('data-slot', 'input')
    await user.click(model)
    await user.click(await within(dialog).findByRole('option', { name: /qwen-3\.5-coder/ }))
    await user.click(within(dialog).getByRole('button', { name: tr('fork.dialog.submit') }))

    await within(dialog).findByText(trPattern('fork.dialog.created'))
    const [fork] = sent.filter((one) => one.method === 'POST' && one.url.endsWith('/forks'))
    expect(fork.body).toMatchObject({
      overrides: { model: 'litellm/example/qwen-3.5-coder', agent: null },
    })
    expect(sent.some((one) => one.url.includes('/api/models?provider=litellm'))).toBe(true)
  })

  it('모델 목록 행은 Add runs 와 같은 문구로 단가를 적는다', async () => {
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')

    await user.click(await within(dialog).findByRole('combobox'))
    expect(await within(dialog).findByRole('option', { name: /glm-5\.2/ })).toHaveTextContent(
      'litellm/z-ai/glm-5.2$0.006 / $6.80 /1M',
    )
    expect(within(dialog).getByRole('option', { name: /qwen-3\.5-coder/ })).toHaveTextContent(
      'litellm/example/qwen-3.5-coder–',
    )
  })

  it('호출을 고치면 결과 칸을 잠그고 원래 결과로 되돌린다', async () => {
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')
    await user.click(
      await within(dialog).findByRole('radio', { name: tr('fork.format.choiceTool') }),
    )
    const result = within(dialog).getByRole('textbox', { name: tr('fork.dialog.result') })
    await user.type(result, ' edited')

    const call = within(dialog).getByRole('textbox', { name: tr('fork.dialog.callArguments') })
    await user.clear(call)
    await user.type(call, '{{"command": "make test"}')

    expect(result).toBeDisabled()
    expect(result).toHaveValue('1 failed')
    expect(within(dialog).getByText(/결과 칸은 실행 결과로 대체되어 잠깁니다/)).toBeInTheDocument()
  })

  it('메시지 칸은 디자인 시스템 textarea 의 최소 높이와 줄 간격을 쓴다', async () => {
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')
    await user.click(
      await within(dialog).findByRole('radio', { name: tr('fork.format.choiceMessage') }),
    )

    const message = within(dialog).getByRole('textbox', { name: tr('fork.dialog.message') })
    expect(message).toHaveClass('min-h-16', 'leading-relaxed', 'resize-y')
  })

  it('strict 라벨은 디자인 시스템 라벨 굵기를 그대로 쓴다', async () => {
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')

    const label = within(dialog).getByText(/Replay 결과가 기록과 다르면 중단/)
    expect(label).not.toHaveClass('font-normal')
  })

  it('호출도 결과도 그대로 두면 fork 를 내지 않는다', async () => {
    const user = userEvent.setup()
    renderView()
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')
    await user.click(
      await within(dialog).findByRole('radio', { name: tr('fork.format.choiceTool') }),
    )

    await user.click(within(dialog).getByRole('button', { name: tr('fork.dialog.submit') }))

    expect(within(dialog).getByRole('alert')).toHaveTextContent(
      /호출이나 결과 중 하나를 수정하세요/,
    )
    expect(sent.filter((one) => one.method === 'POST' && one.url.endsWith('/forks'))).toEqual([])
  })

  it('실험 안에서 연 대화상자는 낸 fork 의 Fork 화면으로 보낸다', async () => {
    const user = userEvent.setup()
    renderView(false, { experiment_id: 'exp-1', variant_id: 'var-1' })
    await openLlmStep()
    await user.click(screen.getByRole('button', { name: tr('trace.explorer.forkHere') }))
    const dialog = await screen.findByRole('dialog')

    await user.click(await within(dialog).findByRole('button', { name: tr('fork.dialog.submit') }))

    expect(
      await within(dialog).findByRole('link', { name: tr('fork.dialog.openForkRun') }),
    ).toHaveAttribute('href', '/experiments/exp-1/forks/fork-run')
  })

  it('도는 실행에서는 fork 진입점을 내지 않는다', async () => {
    renderView(true)
    await openLlmStep()

    expect(
      screen.queryByRole('button', { name: tr('trace.explorer.forkHere') }),
    ).not.toBeInTheDocument()
  })
})
