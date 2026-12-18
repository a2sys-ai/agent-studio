import { describe, expect, it } from 'vitest'

import type { Experiment } from '@/api/queries/experiments'
import i18n from '@/i18n'
import {
  isMine,
  summarize,
  tasksetKeyOf,
  tasksetLabelOf,
  variantLabelOf,
  variantMeanOf,
  variantStatusOf,
  variantsOf,
} from '@/routes/experiments/stats'
import { makeRun } from '@/test/runs'

const EXPERIMENT: Experiment = {
  id: 'experiment-1',
  name: 'evolve',
  description: '',
  owner: 'owner@example.com',
  owner_email: 'owner@example.com',
  visibility: 'public',
  editors: [],
  can: ['view', 'run', 'edit', 'delete_run', 'delete', 'manage_access', 'transfer'],
  notify: true,
  slack_channel: null,
  created_at: '2026-11-01T00:00:00',
}

describe('variantsOf', () => {
  it('groups repeats by variant and numbers them in the order they were made', () => {
    const second = makeRun({ run_id: 'b', variant_id: 'v1', created_at: '2026-11-02T00:00:00' })
    const first = makeRun({ run_id: 'a', variant_id: 'v1', created_at: '2026-11-01T00:00:00' })
    const [variant] = variantsOf([second, first])

    expect(variant.repeats).toEqual([first, second])
  })

  it('puts the variant with the latest start first', () => {
    const old = makeRun({ run_id: 'a', variant_id: 'old', started_at: '2026-11-01T00:00:00' })
    const recent = makeRun({ run_id: 'b', variant_id: 'new', started_at: '2026-11-03T00:00:00' })

    expect(variantsOf([old, recent]).map((v) => v.id)).toEqual(['new', 'old'])
  })
})

describe('variantStatusOf', () => {
  const variant = (...statuses: ('completed' | 'running' | 'failed' | 'stopped')[]) => ({
    id: 'v',
    repeats: statuses.map((status, i) => makeRun({ run_id: `r${i}`, status })),
  })

  it('is running while any repeat is live', () => {
    expect(variantStatusOf(variant('completed', 'running'))).toBe('running')
  })

  it('is stopped only when every repeat stopped', () => {
    expect(variantStatusOf(variant('stopped', 'stopped'))).toBe('stopped')
  })

  it('is failed when every repeat failed or stopped', () => {
    expect(variantStatusOf(variant('failed', 'stopped'))).toBe('failed')
  })

  it('is completed when one repeat finished', () => {
    expect(variantStatusOf(variant('failed', 'completed'))).toBe('completed')
  })
})

describe('variantMeanOf', () => {
  it('averages finished repeats only', () => {
    const variant = {
      id: 'v',
      repeats: [
        makeRun({ run_id: 'a', resolved: 5, done: 10, task_count: 10 }),
        makeRun({ run_id: 'b', resolved: 7, done: 10, task_count: 10 }),
        makeRun({ run_id: 'c', status: 'failed', resolved: 0, done: 0, task_count: 10 }),
      ],
    }
    expect(variantMeanOf(variant)).toBeCloseTo(0.6)
  })

  it('has no mean without a finished repeat', () => {
    expect(variantMeanOf({ id: 'v', repeats: [makeRun({ run_id: 'a', status: 'running' })] })).toBe(
      null,
    )
  })
})

describe('tasksetKeyOf', () => {
  it('groups runs without a taskset by dataset and task list', () => {
    const a = makeRun({ run_id: 'a', task_digest: 'd1' })
    const b = makeRun({ run_id: 'b', task_digest: 'd1' })
    const c = makeRun({ run_id: 'c', task_digest: 'd2' })

    expect(tasksetKeyOf(a)).toBe(tasksetKeyOf(b))
    expect(tasksetKeyOf(a)).not.toBe(tasksetKeyOf(c))
  })

  it('keeps runs of a deleted taskset apart from manual runs of the same task list', () => {
    const deleted = makeRun({
      run_id: 'a',
      task_set_id: null,
      task_set_name: 'base',
      task_digest: 'd1',
    })
    const sameDeleted = makeRun({
      run_id: 'b',
      task_set_id: null,
      task_set_name: 'base',
      task_digest: 'd1',
    })
    const manual = makeRun({
      run_id: 'c',
      task_set_id: null,
      task_set_name: null,
      task_digest: 'd1',
    })

    expect(tasksetKeyOf(deleted)).toBe(tasksetKeyOf(sameDeleted))
    expect(tasksetKeyOf(deleted)).not.toBe(tasksetKeyOf(manual))
  })
})

describe('tasksetLabelOf', () => {
  const names = new Map([['ts-1', 'base']])

  it('shows the taskset name for a run of a taskset that still exists', () => {
    const run = makeRun({ run_id: 'a', task_set_id: 'ts-1', task_set_name: 'base' })

    expect(tasksetLabelOf(run, names)).toBe('base')
  })

  it('marks a run whose taskset was deleted', () => {
    const run = makeRun({ run_id: 'a', task_set_id: null, task_set_name: 'base' })

    expect(tasksetLabelOf(run, names)).toBe(
      i18n.t('datasets.format.deletedTaskset', { name: 'base' }),
    )
    expect(tasksetLabelOf(run, names)).not.toContain('(manual)')
  })

  it('shows the deleted mark in English on the EN screen', async () => {
    await i18n.changeLanguage('en')
    const run = makeRun({ run_id: 'a', task_set_id: null, task_set_name: 'base' })

    expect(tasksetLabelOf(run, names)).toBe('(deleted) base')
  })

  it('shows a run without a taskset as a manual selection', () => {
    const run = makeRun({ run_id: 'a', task_set_id: null, task_set_name: null, task_count: 10 })

    expect(tasksetLabelOf(run, names)).toBe('agent_hackathon_easy:all · 10 tasks (manual)')
  })
})

describe('variantLabelOf', () => {
  it('names the agent, the short commit and the model', () => {
    const run = makeRun({
      run_id: 'a',
      agent_name: 'pi',
      agent_git_sha: 'f4a5b6c7d8',
      model: 'openrouter/upstage/solar-pro4',
    })
    expect(variantLabelOf(run)).toBe('pi @ f4a5b6c · solar-pro4')
  })
})

describe('summarize', () => {
  it('leaves fork runs and other experiments out', () => {
    const runs = [
      makeRun({ run_id: 'a' }),
      makeRun({ run_id: 'f', kind: 'fork' }),
      makeRun({ run_id: 'o', experiment_id: 'other' }),
    ]
    expect(summarize(EXPERIMENT, runs).runs.map((r) => r.run_id)).toEqual(['a'])
  })

  it('takes the best variant mean on the most used taskset', () => {
    const runs = [
      makeRun({ run_id: 'a', variant_id: 'v1', task_set_id: 'main', resolved: 4, task_count: 10 }),
      makeRun({ run_id: 'b', variant_id: 'v1', task_set_id: 'main', resolved: 6, task_count: 10 }),
      makeRun({ run_id: 'c', variant_id: 'v2', task_set_id: 'main', resolved: 8, task_count: 10 }),
      makeRun({ run_id: 'd', variant_id: 'v3', task_set_id: 'side', resolved: 10, task_count: 10 }),
    ]
    const summary = summarize(EXPERIMENT, runs)

    expect(summary.tasksets[0]).toBe('main')
    expect(summary.best).toBeCloseTo(0.8)
  })

  it('counts the owner and the people who ran', () => {
    const runs = [
      makeRun({ run_id: 'a', run_by: 'owner@example.com' }),
      makeRun({ run_id: 'b', run_by: 'other@example.com' }),
    ]
    expect(summarize(EXPERIMENT, runs).people).toEqual(['owner@example.com', 'other@example.com'])
  })
})

describe('isMine', () => {
  it('includes experiments where I only ran', () => {
    const summary = summarize(EXPERIMENT, [makeRun({ run_id: 'a', run_by: 'me@example.com' })])
    expect(isMine(summary, 'me@example.com')).toBe(true)
    expect(isMine(summary, 'nobody@example.com')).toBe(false)
  })
})
