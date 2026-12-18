import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { vi, describe, expect, it } from 'vitest'

import { createQueryClient } from '@/app/queryClient'
import { RunCondition } from '@/routes/runs/RunCondition'
import { makeRun } from '@/test/runs'

describe('RunCondition', () => {
  it('긴 manual taskset 라벨은 값 칸을 넘기지 않고 줄을 바꾼다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('[]', { headers: { 'content-type': 'application/json' } })),
    )
    const label = `terminal-bench/terminal-bench-2-1:sha256:${'7d'.repeat(32)}`
    render(
      <QueryClientProvider client={createQueryClient()}>
        <RunCondition run={makeRun({ run_id: 'a' })} tasksetName={label} />
      </QueryClientProvider>,
    )
    await userEvent.click(screen.getByRole('button', { name: /Condition/ }))

    const row = screen.getByText('Taskset').closest('tr')
    expect(row).toHaveClass('break-all')
    expect(row).toHaveTextContent(label)
  })

  it('Run by 는 머리와 같은 사람 id 로 적는다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('[]', { headers: { 'content-type': 'application/json' } })),
    )
    render(
      <QueryClientProvider client={createQueryClient()}>
        <RunCondition
          run={makeRun({ run_id: 'a', run_by: 'jane.doe@example.com' })}
          tasksetName="ts"
        />
      </QueryClientProvider>,
    )
    await userEvent.click(screen.getByRole('button', { name: /Condition/ }))

    const row = screen.getByText('Run by').closest('tr')
    expect(row).toHaveTextContent('jane.doe')
    expect(row).not.toHaveTextContent('@example.com')
  })
  it('Agent options 행은 고른 값만 이름=값 으로 보이고 agent SDK 는 묶음마다 적는다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('[]', { headers: { 'content-type': 'application/json' } })),
    )
    const user = userEvent.setup()
    const { unmount } = render(
      <QueryClientProvider client={createQueryClient()}>
        <RunCondition
          run={makeRun({
            run_id: 'a',
            agent_options: { reasoning_effort: 'low', max_turns: 40 },
            harbor_version: '0.25.0',
          })}
          tasksetName="ts"
        />
      </QueryClientProvider>,
    )
    const fold = screen.getByRole('button', { name: /Condition/ })
    expect(fold).toHaveTextContent('options reasoning_effort=low, max_turns=40')
    await user.click(fold)
    const row = screen.getByText('Agent options').closest('tr')
    expect(row).toHaveTextContent('reasoning_effort=low, max_turns=40')
    expect(row).not.toHaveTextContent('0.25.0')
    unmount()

    render(
      <QueryClientProvider client={createQueryClient()}>
        <RunCondition
          run={makeRun({
            run_id: 'b',
            agent_options: { run: { max_steps: 50 }, extensions: { retrieval: { top_k: 8 } } },
          })}
          tasksetName="ts"
        />
      </QueryClientProvider>,
    )
    await user.click(screen.getByRole('button', { name: /Condition/ }))
    expect(screen.getByText('Agent options').closest('tr')).toHaveTextContent(
      'run · max_steps=50 / retrieval · top_k=8',
    )
  })
})
