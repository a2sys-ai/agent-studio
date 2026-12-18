import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { SpanNode, SpanTrace } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { TraceComparePanel, type TraceCompareSide } from '@/routes/trace/TraceComparePanel'
import { SIGNED_IN_ME } from '@/test/setup'
import { makeSpan, makeUsage } from '@/test/trace'
import { ACCURACY } from '@/test/scoring'
import { tr, trPattern } from '@/test/tr'

const RUN_A = '11111111-2222-4333-8444-555555555555'
const RUN_B = '66666666-7777-4888-8999-000000000000'

function side(runId: string, trial: string): TraceCompareSide {
  return {
    runId,
    runName: `run-${trial}`,
    trial: { trial_name: trial, resolved: true, reward: 1, cost: null, scoring: ACCURACY },
  }
}

function json(body: unknown) {
  return new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })
}

let traceNodes: (trial: string | null) => SpanNode[]
let wholeSpan: (trial: string | null, spanId: string | null) => SpanNode | null

beforeEach(() => {
  traceNodes = () => [makeSpan({ span_id: 's1', kind: 'tool', name: 'bash' })]
  wholeSpan = () => null
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      const url = new URL(request.url)
      if (url.pathname === '/api/auth/me') return json(SIGNED_IN_ME)
      if (url.pathname.endsWith('/trace')) {
        const trace: SpanTrace = {
          trace_id: url.searchParams.get('trial'),
          nodes: traceNodes(url.searchParams.get('trial')),
        }
        return json(trace)
      }
      if (url.pathname.endsWith('/trace/span')) {
        return json(wholeSpan(url.searchParams.get('trial'), url.searchParams.get('span_id')))
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${url.pathname}`)
    }),
  )
})

function renderPanel() {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <TraceComparePanel
        task="hello-world"
        sides={[side(RUN_A, 'first'), side(RUN_B, 'second')]}
        onClose={() => {}}
      />
    </QueryClientProvider>,
  )
  return screen.findByRole('dialog')
}

describe('TraceComparePanel', () => {
  it('opens two trials without group labels for screens other than comparison', async () => {
    render(
      <QueryClientProvider client={createQueryClient()}>
        <TraceComparePanel
          task="hello-world"
          sides={[side(RUN_A, 'first'), side(RUN_B, 'second')]}
          onClose={() => {}}
        />
      </QueryClientProvider>,
    )

    const panel = await screen.findByRole('dialog')
    await waitFor(() => expect(within(panel).getAllByTitle(/^tool bash/)).toHaveLength(2))
    expect(
      within(panel).getByRole('heading', { name: 'Trace 비교 · hello-world' }),
    ).toBeInTheDocument()
    expect(within(panel).getByText('run-first')).toBeInTheDocument()
    expect(within(panel).getByText('run-second')).toBeInTheDocument()
    expect(within(panel).queryByText(/Baseline/)).not.toBeInTheDocument()
  })

  it('keeps Close outside the scrolled body and draws one panel per side', async () => {
    const panel = await renderPanel()

    expect(within(panel).getByRole('button', { name: 'Close' }).closest('form')).toBeNull()
    const hints = within(panel).getAllByText(
      new RegExp(
        `${trPattern('trace.comparePanel.pickLeft').source}|${trPattern('trace.comparePanel.pickRight').source}`,
      ),
    )
    expect(hints[0].parentElement).toHaveClass('border')
    expect(hints[1].parentElement).toHaveClass('border')
    expect(hints[0].parentElement).not.toBe(hints[1].parentElement)
  })

  it('diffs only the messages each llm span added unless the full input is asked for', async () => {
    const system = { role: 'system', content: 'You are an agent' }
    traceNodes = (trial) => {
      const reply = { role: 'assistant', content: trial === 'first' ? 'ls' : 'pwd' }
      return [
        makeSpan({ span_id: 'l1', name: 'step-1', start: 1, input: [system] }),
        makeSpan({ span_id: 'l2', name: 'step-2', start: 2, input: [system, reply] }),
      ]
    }
    const panel = await renderPanel()
    await waitFor(() => expect(within(panel).getAllByTitle(/^llm step-2/)).toHaveLength(2))
    const [left, right] = within(panel).getAllByTitle(/^llm step-2/)
    await userEvent.click(left)
    await userEvent.click(right)

    expect(within(panel).getByRole('radio', { name: 'New' })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(within(panel).getByText(tr('trace.comparePanel.onlyNewNote'))).toBeInTheDocument()
    expect(within(panel).queryByText(/"content": "You are an agent"/)).not.toBeInTheDocument()

    await userEvent.click(within(panel).getByRole('radio', { name: 'Full' }))

    expect(within(panel).getAllByText(/"content": "You are an agent"/).length).toBeGreaterThan(0)
  })

  it('marks each tool row as succeeded, failed, or unrecorded and leaves llm rows bare', async () => {
    traceNodes = () => [
      makeSpan({ span_id: 'l1', name: 'think', start: 1 }),
      makeSpan({ span_id: 't1', kind: 'tool', name: 'bash', start: 2, ok: true }),
      makeSpan({ span_id: 't2', kind: 'tool', name: 'grep', start: 3, ok: false }),
      makeSpan({ span_id: 't3', kind: 'tool', name: 'cat', start: 4, ok: null }),
    ]
    const panel = await renderPanel()
    await waitFor(() => expect(within(panel).getAllByTitle(/^tool cat/)).toHaveLength(2))
    const [bash] = within(panel).getAllByTitle(/^tool bash/)
    const [grep] = within(panel).getAllByTitle(/^tool grep/)
    const [cat] = within(panel).getAllByTitle(/^tool cat/)
    const [think] = within(panel).getAllByTitle(/^llm think/)

    expect(within(bash).getByLabelText(tr('trace.tree.succeeded'))).toBeInTheDocument()
    expect(within(grep).getByLabelText(tr('trace.tree.failed'))).toBeInTheDocument()
    expect(within(cat).getByLabelText(tr('trace.tree.noOutcome'))).toBeInTheDocument()
    expect(within(think).queryByLabelText(/성공|실패/)).not.toBeInTheDocument()
  })

  it('offers no New scope for spans that are not llm spans', async () => {
    const panel = await renderPanel()
    await waitFor(() => expect(within(panel).getAllByTitle(/^tool bash/)).toHaveLength(2))
    const [left, right] = within(panel).getAllByTitle(/^tool bash/)
    await userEvent.click(left)
    await userEvent.click(right)

    expect(within(panel).queryByRole('radio', { name: 'New' })).not.toBeInTheDocument()
  })

  it('shows each picked span as recorded on the Original tab', async () => {
    traceNodes = (trial) => [
      makeSpan({
        span_id: 'l1',
        name: 'step-1',
        input: [{ role: 'user', content: 'shared question' }],
        output: { role: 'assistant', content: trial === 'first' ? 'left answer' : 'right answer' },
      }),
    ]
    const panel = await renderPanel()
    await waitFor(() => expect(within(panel).getAllByTitle(/^llm step-1/)).toHaveLength(2))
    await userEvent.click(within(panel).getByRole('radio', { name: 'Original' }))

    // Each side opens its first span before anything is picked.
    expect(within(panel).getByText('left answer')).toBeInTheDocument()
    expect(within(panel).getByText('right answer')).toBeInTheDocument()
    expect(within(panel).queryByRole('radio', { name: 'Split' })).not.toBeInTheDocument()
    // Input starts folded, and unfolding it shows it on that side only.
    expect(within(panel).queryByText('shared question')).not.toBeInTheDocument()
    await userEvent.click(within(panel).getAllByRole('button', { name: /^input/i })[0])
    expect(within(panel).getAllByText('shared question')).toHaveLength(1)
  })

  it('shows how the right trial differs from the left in the header', async () => {
    traceNodes = (trial) =>
      trial === 'first'
        ? [makeSpan({ span_id: 'a', end: 2, usage: makeUsage({ input_tokens: 100 }) })]
        : [
            makeSpan({ span_id: 'b', end: 1, usage: makeUsage({ input_tokens: 1000 }) }),
            makeSpan({ span_id: 'c', start: 1, end: 5, usage: makeUsage({ input_tokens: 500 }) }),
          ]
    const left = side(RUN_A, 'first')
    const right = side(RUN_B, 'second')
    render(
      <QueryClientProvider client={createQueryClient()}>
        <TraceComparePanel
          task="hello-world"
          sides={[
            { ...left, trial: { ...left.trial, cost: 0.5 } },
            { ...right, trial: { ...right.trial, cost: 0.2 } },
          ]}
          onClose={() => {}}
        />
      </QueryClientProvider>,
    )
    const panel = await screen.findByRole('dialog')

    expect(await within(panel).findByText('+3.00s')).toBeInTheDocument()
    expect(within(panel).getByText('+1')).toBeInTheDocument()
    expect(within(panel).getByText('+1.4k')).toBeInTheDocument()
    expect(within(panel).getByText('−$0.300')).toBeInTheDocument()
  })

  it('diffs the whole body once the Original tab has fetched it', async () => {
    traceNodes = (trial) => [
      makeSpan({
        span_id: `t-${trial}`,
        kind: 'tool',
        name: 'bash',
        output: trial === 'first' ? 'head …' : 'other',
        output_truncated: trial === 'first',
      }),
    ]
    wholeSpan = (trial, spanId) =>
      makeSpan({
        span_id: spanId ?? '',
        kind: 'tool',
        name: 'bash',
        output: `${trial} whole body`,
        usage: makeUsage({ input_tokens: 1234 }),
      })
    const panel = await renderPanel()
    await waitFor(() => expect(within(panel).getAllByTitle(/^tool bash/)).toHaveLength(2))
    const [left, right] = within(panel).getAllByTitle(/^tool bash/)
    await userEvent.click(left)
    await userEvent.click(right)

    await userEvent.click(within(panel).getByRole('radio', { name: 'Original' }))
    await userEvent.click(within(panel).getByRole('button', { name: tr('trace.node.fetchAll') }))
    await within(panel).findByText('first whole body')
    // The fetched body's usage also reaches the header's input token count.
    const header = within(panel).getAllByText('input token')[0].closest('div')
    expect(header).toHaveTextContent('1.2k')
    await userEvent.click(within(panel).getByRole('radio', { name: 'Diff' }))

    const lineText = (_: string, element: Element | null) =>
      element?.tagName === 'DIV' && element.textContent === '−first whole body'
    expect(within(panel).getByText(lineText)).toBeInTheDocument()
  })

  it('lists both sides in one column on Unified and in two on Split', async () => {
    traceNodes = (trial) => [
      makeSpan({ span_id: `t-${trial}`, kind: 'tool', name: 'bash', output: `same\n${trial}` }),
    ]
    const panel = await renderPanel()
    await waitFor(() => expect(within(panel).getAllByTitle(/^tool bash/)).toHaveLength(2))
    const [left, right] = within(panel).getAllByTitle(/^tool bash/)
    await userEvent.click(left)
    await userEvent.click(right)
    const line = (text: string) =>
      within(panel).getByText(
        (_, element) => element?.tagName === 'DIV' && element.textContent === text,
      )
    // Split puts removed and added lines in a two-column grid, Unified in one list.
    const columns = () => line('−first').parentElement?.classList.contains('grid-cols-2')

    await userEvent.click(within(panel).getByRole('radio', { name: 'Unified' }))
    expect(columns()).toBe(false)
    expect(line('−first').parentElement).toBe(line('+second').parentElement)

    await userEvent.click(within(panel).getByRole('radio', { name: 'Split' }))
    expect(columns()).toBe(true)
  })

  it('shows the oversized diff as raw text and has no fold button on the panel header', async () => {
    traceNodes = (trial) => [
      makeSpan({
        span_id: `t-${trial}`,
        kind: 'tool',
        name: 'bash',
        input: (trial === 'first' ? 'a\n' : 'b\n').repeat(6000),
      }),
    ]
    const panel = await renderPanel()
    await waitFor(() => expect(within(panel).getAllByTitle(/^tool bash/)).toHaveLength(2))
    const [left, right] = within(panel).getAllByTitle(/^tool bash/)
    await userEvent.click(left)
    await userEvent.click(right)
    const tooFar = /두 본문이 너무 많이 달라/

    expect(within(panel).getByText(tooFar)).toBeInTheDocument()
    // When the line diff gives up, both raw bodies still show side by side.
    const raw = (body: string) =>
      within(panel).getByText(
        (_, element) => element?.tagName === 'SPAN' && element.textContent === body,
      )
    expect(raw('a\n'.repeat(6000))).toBeInTheDocument()
    expect(raw('b\n'.repeat(6000))).toBeInTheDocument()

    expect(within(panel).queryByRole('button', { name: /^(접기|펴기)$/ })).not.toBeInTheDocument()
  })
})
