import { describe, expect, it } from 'vitest'

import type { components } from '@/api/generated'
import { compareView } from '@/api/queries/insights'

type CompareResponse = components['schemas']['CompareResult']
type Statuses = components['schemas']['Contrast']['axes']

function responseWith(axes: Statuses): CompareResponse {
  const group = {
    name: 'G',
    run_ids: [],
    in_progress: [],
    fetch_failed: [],
    withheld: [],
    success_rate: { value: 0.5, observed: 1, planned: 1 },
    trial_metrics: [],
    success_std: null,
    runs: [],
  }
  return {
    comparable: true,
    reason: null,
    tasks_in_scope: 1,
    excluded_tasks: [],
    groups: [
      { ...group, contrasts: [null, null] },
      {
        ...group,
        contrasts: [{ axes, success_delta: { value: 0, tasks: 1 }, trial_metrics: {} }, null],
      },
    ],
    tasks: [],
    conditions: [],
    resamples: 10000,
    seed: 294,
  }
}

const MIXED: Statuses = { model: 'differs', agent: 'unknown', harness: 'match', config: 'match' }

describe('compareView', () => {
  it('Baseline 과 다른 축과 기록되지 않은 축을 각각 모은다', () => {
    expect(compareView(responseWith(MIXED), 0).groups[1].condition).toEqual({
      differs: ['model'],
      unknown: ['agent'],
    })
  })

  it('기준 그룹 자신은 판정이 없다', () => {
    expect(compareView(responseWith(MIXED), 0).groups[0].condition).toBeNull()
  })

  it('Task 칸의 차이는 기준 칸과의 뺄셈이고 기준 칸이 없으면 null 이다', () => {
    const cell = (rate: number) => ({
      planned: 2,
      resolved: rate * 2,
      exceptions: 0,
      ungraded: 0,
      not_run: 0,
      trials: [],
      success_rate: rate,
      metrics: {},
      tool_names: [],
      tool_names_observed: 0,
    })
    const response = {
      ...responseWith(MIXED),
      tasks: [
        { task: 'both', in_scope: true, cells: [cell(0.5), cell(1)] },
        { task: 'no-base', in_scope: false, cells: [null, cell(1)] },
      ],
    }

    const [both, noBase] = compareView(response, 0).tasks

    expect(both.cells.map((item) => item?.success_delta)).toEqual([null, 0.5])
    expect(noBase.cells.map((item) => item?.success_delta)).toEqual([undefined, null])
    expect(compareView(response, 1).tasks[0].cells[0]?.success_delta).toBe(-0.5)
  })

  it('시도가 0 인 칸(trial 이 모두 미채점)은 기준이든 대상이든 차이가 없다 (#1044)', () => {
    const cell = (planned: number, rate: number) => ({
      planned,
      resolved: rate * planned,
      exceptions: 0,
      ungraded: planned ? 0 : 1,
      not_run: 0,
      trials: [],
      success_rate: rate,
      metrics: {},
      tool_names: [],
      tool_names_observed: 0,
    })
    const response = {
      ...responseWith(MIXED),
      tasks: [{ task: 't', in_scope: true, cells: [cell(1, 1), cell(0, 0)] }],
    }

    expect(compareView(response, 0).tasks[0].cells[1]?.success_delta).toBeNull()
    expect(compareView(response, 1).tasks[0].cells[0]?.success_delta).toBeNull()
  })
})
