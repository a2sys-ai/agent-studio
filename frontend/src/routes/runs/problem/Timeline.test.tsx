import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import { Timeline } from '@/routes/runs/problem/Timeline'
import { barClass, traceModel } from '@/routes/trace/format'
import { makeSpan } from '@/test/trace'
import { tr } from '@/test/tr'

const TURN = makeSpan({ span_id: 'turn0001', kind: 'turn', name: 'agent', start: 0, end: 30 })
const LLM = makeSpan({ span_id: 'llm00001', parent_span_id: 'turn0001', start: 1, end: 5 })
const TOOL = makeSpan({
  span_id: 'tool0001',
  parent_span_id: 'turn0001',
  kind: 'tool',
  name: 'bash',
  start: 6,
  end: 9,
})
// step 이 llm, tool 을 시간으로 감싼다(terminus-2 의 24초 step 처럼).
const STEP = makeSpan({ span_id: 'step0006', kind: 'step', name: 'step 6', start: 1, end: 25 })

function renderTimeline(nodes = [TURN, LLM, TOOL]) {
  render(
    <MemoryRouter>
      <Timeline model={traceModel(nodes)} ending="" traceTo={(id) => `/trace?span=${id}`} />
    </MemoryRouter>,
  )
  return screen.getByRole('group', { name: tr('runs.timeline.axisLabel') })
}

/** 막대가 놓인 줄의 위아래(px). 줄은 `top-[Npx]` 와 `h-[Npx]`(`h-2` 는 8px) 클래스로 정한다. */
function laneOf(bar: HTMLElement) {
  const top = Number(/top-\[(\d+)px\]/.exec(bar.className)?.[1])
  const height = /\bh-2\b/.test(bar.className)
    ? 8
    : Number(/\bh-\[(\d+)px\]/.exec(bar.className)?.[1])
  return { top, bottom: top + height }
}

function legendItems() {
  return screen.getAllByText(/^(turn|step|llm|tool|failed)$/).map((item) => item.textContent)
}

describe('Timeline', () => {
  it('step 막대는 tool 줄이 아닌 따로 된 줄에 미니맵의 step 색으로 그린다', () => {
    const axis = renderTimeline([TURN, STEP, LLM, TOOL])

    const step = within(axis).getByRole('button', { name: 'step step 6' })
    const tool = within(axis).getByRole('button', { name: 'tool bash' })
    const llm = within(axis).getByRole('button', { name: 'llm moonshotai/kimi-k2' })
    const turn = within(axis).getByRole('button', { name: 'turn agent' })
    // turn, step, llm, tool 순서로 위아래가 겹치지 않고 46px 시간축 안에 든다.
    const lanes = [turn, step, llm, tool].map(laneOf)
    lanes.forEach((lane, index) => {
      expect(lane.bottom).toBeGreaterThan(lane.top)
      expect(lane.bottom).toBeLessThanOrEqual(lanes[index + 1]?.top ?? 46)
    })
    expect(axis).toHaveClass('h-[46px]')
    expect(step).toHaveClass(barClass('step'))
    expect(tool).toHaveClass('bg-chart-2')
    expect(llm).toHaveClass('bg-chart-1')
  })

  it('실패한 step 은 step 줄에 실패 색으로 그린다', () => {
    const axis = renderTimeline([TURN, { ...STEP, ok: false }, LLM, TOOL])

    const step = within(axis).getByRole('button', { name: 'step step 6' })
    expect(step).toHaveClass('bg-crit')
    expect(step).not.toHaveClass(barClass('step'))
    expect(laneOf(step).top).toBeLessThan(
      laneOf(within(axis).getByRole('button', { name: 'llm moonshotai/kimi-k2' })).top,
    )
  })

  it('step 이 있으면 범례에 step 을 turn 과 llm 사이에 미니맵의 색으로 적는다', () => {
    renderTimeline([TURN, STEP, LLM, TOOL])

    expect(legendItems()).toEqual(['turn', 'step', 'llm', 'tool', 'failed'])
    const swatch = screen.getByText('step').querySelector('i')
    expect(swatch).toHaveClass(barClass('step'))
  })

  it('step 이 없으면 줄과 범례가 그대로다', () => {
    const axis = renderTimeline()

    expect(legendItems()).toEqual(['turn', 'llm', 'tool', 'failed'])
    expect(axis).toHaveClass('h-[46px]')
    const lane = (name: string) => laneOf(within(axis).getByRole('button', { name }))
    expect(lane('turn agent')).toEqual({ top: 3, bottom: 11 })
    expect(lane('llm moonshotai/kimi-k2')).toEqual({ top: 15, bottom: 26 })
    expect(lane('tool bash')).toEqual({ top: 30, bottom: 41 })
  })

  it('user, system 메시지 span 은 시간축에 그리지 않는다', () => {
    // Spans built from ATIF user and system steps have no time window of their own (#1849).
    const system = makeSpan({
      span_id: 'sys00001',
      kind: 'system',
      name: 'step 1',
      start: 1,
      end: 1,
    })
    const user = makeSpan({ span_id: 'user0002', kind: 'user', name: 'step 2', start: 1, end: 1 })
    const axis = renderTimeline([TURN, system, user, LLM, TOOL])

    expect(
      within(axis)
        .getAllByRole('button')
        .map((bar) => bar.getAttribute('aria-label')),
    ).toEqual(['turn agent', 'llm moonshotai/kimi-k2', 'tool bash'])
  })
})
