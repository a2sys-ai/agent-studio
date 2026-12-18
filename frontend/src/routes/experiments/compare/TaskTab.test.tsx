import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { CompareResult } from '@/api/queries/insights'
import i18n from '@/i18n'
import { countedOf, EMPTY_SETUP } from '@/routes/experiments/compare/selection'
import { TaskTab } from '@/routes/experiments/compare/TaskTab'
import { variantsOf } from '@/routes/experiments/stats'
import { makeRun } from '@/test/runs'
import { REVIEWBENCH } from '@/test/scoring'
import { trPattern } from '@/test/tr'

const compared = ['a', 'b'].flatMap((name) =>
  variantsOf([makeRun({ run_id: name, variant_id: `v-${name}`, experiment_id: 'x1' })]),
)

const cell = {
  planned: 1,
  resolved: 1,
  exceptions: 0,
  ungraded: 0,
  not_run: 0,
  success_rate: 1,
  success_delta: null,
  metrics: {},
  trials: [],
  tool_names: [],
  tool_names_observed: 0,
}

const resultOf = (cells: object[]) =>
  ({
    comparable: true,
    reason: null,
    tasks_in_scope: 1,
    excluded_tasks: [],
    conditions: [],
    resamples: 10000,
    seed: 1,
    groups: compared.map(() => ({ withheld: [] })),
    tasks: [{ task: 'regex-log', in_scope: true, cells }],
  }) as unknown as CompareResult

function renderTab(result = resultOf([cell, cell]), groups = compared) {
  render(
    <TaskTab
      setup={EMPTY_SETUP}
      compared={groups}
      base={groups[0]}
      experimentId="x1"
      experimentNames={new Map()}
      result={result}
      taskFilter="all"
      onTaskFilter={() => {}}
      picksReset={0}
    />,
  )
}

describe('TaskTab', () => {
  it('writes – instead of 0 in the Task filter before the comparison arrives', () => {
    render(
      <TaskTab
        setup={EMPTY_SETUP}
        compared={compared}
        base={compared[0]}
        experimentId="x1"
        experimentNames={new Map()}
        result={undefined}
        taskFilter="all"
        onTaskFilter={() => {}}
        picksReset={0}
      />,
    )

    expect(screen.getByRole('radio', { name: 'All tasks (–)' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Different across runs (–)' })).toBeInTheDocument()
    expect(screen.queryByText(/\(0\)/)).not.toBeInTheDocument()
  })

  it('counts the tasks in the Task filter once the comparison arrived', () => {
    renderTab()

    expect(screen.getByRole('radio', { name: 'All tasks (1)' })).toBeInTheDocument()
  })

  it('counts the cell numbers over finished repeats', () => {
    renderTab()

    expect(
      screen.getByText(trPattern('experiments.taskTab.successHint', { mode: /.*/ })),
    ).toBeInTheDocument()
    expect(screen.queryByText(/예정 시도 수/)).not.toBeInTheDocument()
    expect(screen.getByRole('radiogroup', { name: 'Task filter' })).toBeInTheDocument()
  })

  it('marks a cell that recorded exceptions and explains the number in the hint', () => {
    renderTab(resultOf([{ ...cell, exceptions: 2 }, cell]))

    expect(screen.getByRole('img', { name: '예외가 기록된 반복 2개' })).toBeInTheDocument()
    expect(screen.getAllByRole('img', { name: /예외가 기록된 반복/ })).toHaveLength(1)
    expect(screen.getByText(/숫자는 예외가\s*기록된 반복 수입니다/)).toBeInTheDocument()
  })

  it('switches the hint and the exception mark to English without remounting (#1766)', async () => {
    renderTab(resultOf([{ ...cell, exceptions: 2 }, cell]))
    expect(
      screen.getByText(/모든 task를 보여 줍니다\. Baseline보다 성공률이 낮은 Run이 있는/),
    ).toBeInTheDocument()

    await act(() => i18n.changeLanguage('en'))

    expect(screen.getByRole('img', { name: '2 repeats recorded an exception' })).toBeInTheDocument()
    expect(
      screen.getByText(/Shows every task\. Tasks with worse performance than the Baseline/),
    ).toBeInTheDocument()
    expect(screen.queryByText(/[가-힣]/)).not.toBeInTheDocument()
  })

  it('draws no exception mark when no repeat recorded an exception', () => {
    renderTab()

    expect(screen.queryByRole('img', { name: /예외가 기록된 반복/ })).not.toBeInTheDocument()
  })

  it('counts observed trials over finished repeats on other metrics', async () => {
    renderTab()
    await userEvent.click(screen.getByRole('combobox', { name: 'Metric' }))
    await userEvent.click(await screen.findByRole('option', { name: 'Avg cost per task' }))

    expect(screen.getByText(/값이 있는 trial 수 \/ 끝난 반복 수입니다/)).toBeInTheDocument()
  })

  it('draws the task name as a design-system text link that opens the row', async () => {
    renderTab()

    const toggle = screen.getByRole('button', { name: 'regex-log' })
    expect(toggle).toHaveAttribute('data-slot', 'text-link')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
  })

  it('opens the row with the Space key like a native button', async () => {
    renderTab()

    const toggle = screen.getByRole('button', { name: 'regex-log' })
    toggle.focus()
    await userEvent.keyboard(' ')
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
  })

  it('marks a trial that was never graded as stopped', async () => {
    const trial = (trial_name: string, resolved: boolean, reward: number | null) => ({
      run_id: 'a',
      run_name: null,
      trial_name,
      resolved,
      reward,
      cost: null,
      mean_scored: false,
    })
    const withTrials = {
      ...cell,
      trials: [trial('t-ok', true, 1), trial('t-bad', false, 0), trial('t-cut', false, null)],
    }
    renderTab(resultOf([withTrials, withTrials]))
    await userEvent.click(screen.getByRole('button', { name: 'regex-log' }))

    const rowOf = (name: string) => screen.getAllByText(name)[0].closest('div')!
    expect(within(rowOf('t-ok')).getByText('resolved')).toBeInTheDocument()
    expect(within(rowOf('t-bad')).getByText('failed')).toBeInTheDocument()
    expect(within(rowOf('t-cut')).getByText('stopped')).toBeInTheDocument()
  })

  it('gives table cells no vertical padding of their own', async () => {
    renderTab()
    await userEvent.click(screen.getByRole('button', { name: 'regex-log' }))

    for (const td of within(screen.getByRole('table')).getAllByRole('cell'))
      expect(td.className).not.toContain('py-2.5')
  })

  it('counts the graded trials of a repeat that failed on one ungraded trial (#1044)', () => {
    // The fourth of five repeats failed because regex-log went ungraded; only that trial is dropped.
    const repeats = [1, 2, 3, 4, 5].map((n) =>
      makeRun({
        run_id: `max-${n}`,
        variant_id: 'v-max',
        experiment_id: 'x1',
        created_at: `2026-11-18T10:0${n}:00`,
        ...(n === 4 ? { status: 'failed' as const, ungraded_trials: 1 } : {}),
      }),
    )
    const [max] = variantsOf(repeats)
    expect(countedOf(EMPTY_SETUP, max)).toHaveLength(5)
    const result = {
      ...resultOf([]),
      groups: [{ withheld: [] }],
      tasks: [
        { task: 'fix-git', in_scope: true, cells: [{ ...cell, planned: 5, resolved: 5 }] },
        {
          task: 'regex-log',
          in_scope: true,
          cells: [{ ...cell, planned: 4, resolved: 4, ungraded: 1 }],
        },
      ],
    } as unknown as CompareResult
    render(
      <TaskTab
        setup={EMPTY_SETUP}
        compared={[max]}
        base={max}
        experimentId="x1"
        experimentNames={new Map()}
        result={result}
        taskFilter="all"
        onTaskFilter={() => {}}
        picksReset={0}
      />,
    )

    const rowOf = (task: string) => screen.getByRole('button', { name: task }).closest('tr')!
    expect(within(rowOf('fix-git')).getByText('5/5')).toBeInTheDocument()
    // An ungraded trial counts in neither part of the fraction and is shown apart.
    expect(within(rowOf('regex-log')).getByText('4/4')).toBeInTheDocument()
    expect(
      within(rowOf('regex-log')).getByRole('img', { name: '채점을 받지 못한 trial 1개' }),
    ).toHaveTextContent('1')
    expect(within(rowOf('fix-git')).queryByRole('img', { name: /채점을 받지 못한/ })).toBeNull()
  })

  it('연속 점수 비교는 Task filter 없이 모든 task 를 보이고 칸이 반복 평균 점수다', () => {
    const scored = ['a', 'b'].flatMap((name) =>
      variantsOf([
        makeRun({
          run_id: name,
          variant_id: `v-${name}`,
          experiment_id: 'x1',
          mean_scored: true,
          scoring: REVIEWBENCH,
        }),
      ]),
    )
    renderTab(
      resultOf([
        { ...cell, success_rate: 0.62 },
        { ...cell, success_rate: 0.2 },
      ]),
      scored,
    )

    expect(screen.queryByRole('radiogroup', { name: 'Task filter' })).toBeNull()
    expect(screen.getByRole('combobox', { name: 'Metric' })).toHaveTextContent('Score')
    expect(screen.getByText('62.0')).toBeInTheDocument()
    expect(screen.getByText(/반복 평균 점수/)).toBeInTheDocument()
  })

  const threeTrials = () => {
    const trial = (trial_name: string) => ({
      run_id: 'a',
      run_name: null,
      trial_name,
      resolved: true,
      reward: 1,
      cost: null,
      mean_scored: false,
    })
    return resultOf([{ ...cell, trials: [trial('t-1'), trial('t-2'), trial('t-3')] }, cell])
  }

  it('disables the third trial and enables Compare traces once two trials are picked', async () => {
    renderTab(threeTrials())
    await userEvent.click(screen.getByRole('button', { name: 'regex-log' }))

    const [first, second, third] = screen.getAllByRole('checkbox')
    const compare = screen.getByRole('button', { name: 'Compare traces' })
    expect(compare).toBeDisabled()
    await userEvent.click(first)
    expect(compare).toBeDisabled()
    await userEvent.click(second)

    expect(first).toBeChecked()
    expect(second).toBeChecked()
    expect(third).not.toBeChecked()
    expect(third).toBeDisabled()
    expect(compare).toBeEnabled()
  })

  it('clears the picked trials when the row is closed and opened again', async () => {
    renderTab(threeTrials())
    const toggle = screen.getByRole('button', { name: 'regex-log' })
    await userEvent.click(toggle)
    const [first, second] = screen.getAllByRole('checkbox')
    await userEvent.click(first)
    await userEvent.click(second)
    expect(screen.getByRole('button', { name: 'Compare traces' })).toBeEnabled()

    await userEvent.click(toggle)
    await userEvent.click(toggle)

    const boxes = screen.getAllByRole('checkbox')
    expect(boxes).toHaveLength(3)
    for (const box of boxes) {
      expect(box).not.toBeChecked()
      expect(box).toBeEnabled()
    }
    expect(screen.getByRole('button', { name: 'Compare traces' })).toBeDisabled()
  })
})
