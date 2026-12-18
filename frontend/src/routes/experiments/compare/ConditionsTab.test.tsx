import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { createQueryClient } from '@/app/queryClient'
import { ConditionsTab } from '@/routes/experiments/compare/ConditionsTab'
import { EMPTY_SETUP } from '@/routes/experiments/compare/selection'
import { variantsOf, type Variant } from '@/routes/experiments/stats'
import { makeRun } from '@/test/runs'
import { tr } from '@/test/tr'

const columns = ['a', 'b'].flatMap((name) =>
  variantsOf([
    makeRun({
      run_id: name,
      variant_id: `v-${name}`,
      experiment_id: 'x1',
      agent_runtime: name === 'a' ? 'harbor' : null,
    }),
  ]),
)

const conditions = {
  conditions: [
    { name: 'agent', axis: 'agent', values: [['agent-prototype'], ['agent-prototype']] },
    { name: 'model', axis: 'model', values: [['solar-open2'], ['solar-pro3']] },
    { name: 'agent_log_level', axis: 'config', values: [['default'], ['debug']] },
  ],
  axes: [null, { model: 'differs', agent: 'match', harness: 'match', config: 'match' }],
}

let bodies: unknown[] = []

beforeEach(() => {
  bodies = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const path = new URL(request.url).pathname
      if (path === '/api/insights/compare/conditions') {
        bodies.push(await request.json())
        return new Response(JSON.stringify(conditions), {
          headers: { 'content-type': 'application/json' },
        })
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${path}`)
    }),
  )
})

function renderTab(shown: Variant[] = columns) {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <ConditionsTab setup={EMPTY_SETUP} columns={shown} base={shown[0] ?? null} />
    </QueryClientProvider>,
  )
}

describe('ConditionsTab', () => {
  it('gives table cells no vertical padding of their own', async () => {
    renderTab()
    await screen.findByText('solar-pro3')

    for (const td of within(screen.getByRole('table')).getAllByRole('cell'))
      expect(td.className).not.toContain('py-2.5')
  })

  it('labels the log level the way Add runs does', async () => {
    renderTab()
    await screen.findByText('solar-pro3')

    const row = screen.getByText('Log level').closest('tr')!
    const [, first, second] = within(row).getAllByRole('cell')
    expect(first).toHaveTextContent(/^Default$/)
    expect(second).toHaveTextContent(/^Debug$/)
  })

  it('adds the runtime under the agent name when the run has one', async () => {
    renderTab()
    await screen.findByText('solar-pro3')

    const row = screen.getByText('Agent').closest('tr')!
    const [, first, second] = within(row).getAllByRole('cell')
    expect(first).toHaveTextContent('agent-prototypeharbor')
    expect(second).toHaveTextContent(/^agent-prototype$/)
  })

  it('asks for every column it is given and marks the axes that differ from the baseline (#747)', async () => {
    renderTab()

    expect(await screen.findByText('solar-pro3')).toBeInTheDocument()
    expect(bodies).toEqual([
      { groups: [[columns[0].repeats[0].id], [columns[1].repeats[0].id]], baseline: 0 },
    ])
    const first = screen.getByText(tr('experiments.conditionsTab.differsRow')).closest('tr')!
    expect(within(first).getAllByRole('cell')[2]).toHaveTextContent(/model/i)
  })

  it('draws nothing, neither title nor empty notice, without a run (#747)', () => {
    const { container } = renderTab([])

    expect(container).toBeEmptyDOMElement()
    expect(bodies).toEqual([])
  })
})
