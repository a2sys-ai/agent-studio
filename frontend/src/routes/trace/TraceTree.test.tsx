import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { traceModel } from '@/routes/trace/format'
import { TraceTree } from '@/routes/trace/TraceTree'
import { makeSpan } from '@/test/trace'

/** Render with a set axis width; the default stub never calls ResizeObserver, so width is 0 */
function renderWithAxisWidth(width: number, total: number) {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      private readonly notify: () => void
      constructor(notify: () => void) {
        this.notify = notify
      }
      observe() {
        this.notify()
      }
      disconnect() {}
    },
  )
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ width } as DOMRect)
  const model = traceModel([
    makeSpan({ span_id: 't1', kind: 'turn', name: 'turn 1', start: 0, end: total }),
  ])
  render(
    <TraceTree model={model} open={new Set()} keep={null} selected={null} onSelect={() => {}} />,
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('TraceTree 툴팁', () => {
  it('이름이 종류로 시작하는 span 은 종류를 한 번만 적는다', () => {
    const model = traceModel([
      makeSpan({ span_id: 't1', kind: 'turn', name: 'terminus-2', start: 0, end: 10 }),
      makeSpan({ span_id: 'u1', kind: 'user', name: 'step 1', parent_span_id: 't1' }),
      makeSpan({ span_id: 's1', kind: 'step', name: 'step 2', parent_span_id: 't1', end: 4 }),
      makeSpan({ span_id: 'l1', kind: 'llm', name: 'gpt-5', parent_span_id: 's1', end: 4 }),
    ])
    render(
      <TraceTree
        model={model}
        open={new Set(['t1', 's1'])}
        keep={null}
        selected={null}
        onSelect={() => {}}
      />,
    )

    const titles = screen.getAllByRole('button').map((button) => button.title)
    expect(titles.find((title) => title.startsWith('step'))).toMatch(/^step 2 · /)
    expect(titles.find((title) => title.startsWith('user'))).toMatch(/^user step 1 · /)
    expect(titles).toContainEqual(expect.stringMatching(/^turn terminus-2 · /))
    expect(titles).toContainEqual(expect.stringMatching(/^llm gpt-5 · /))
    expect(titles.join('\n')).not.toContain('step step')
  })
})

describe('TraceTree 가로축', () => {
  it('눈금이 총량 하나만 남는 좁은 칸에서도 그 라벨을 칸 오른쪽 끝에 맞춘다', () => {
    renderWithAxisWidth(40, 1483)

    expect(screen.queryByText('0')).not.toBeInTheDocument()
    expect(screen.getByText('24m43s')).toHaveClass('-translate-x-full')
  })

  it('0 눈금은 칸 왼쪽 끝에 맞춘다', () => {
    renderWithAxisWidth(400, 1483)

    expect(screen.getByText('0')).not.toHaveClass('-translate-x-full')
    expect(screen.getByText('0')).not.toHaveClass('-translate-x-1/2')
    expect(screen.getByText('24m43s')).toHaveClass('-translate-x-full')
  })
})
