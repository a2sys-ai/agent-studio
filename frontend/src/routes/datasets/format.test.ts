import { describe, expect, it } from 'vitest'

import type { TaskStats } from '@/api/queries/catalog'
import {
  datasetNetworkText,
  duplicateName,
  solveCellOf,
  sortTasks,
  taskDuration,
} from '@/routes/datasets/format'
import { tr } from '@/test/tr'

const stat = (task: string, over: Partial<TaskStats> = {}): TaskStats => ({
  task,
  attempts: 4,
  solved: 2,
  solve_time: { avg: 600, min: 300, max: 900, count: 2 },
  solve_cost: { avg: 0.2, min: 0.1, max: 0.3, count: 2 },
  fastest: null,
  cheapest: null,
  ...over,
})

describe('taskDuration', () => {
  it('1시간 미만은 분과 초, 이상은 시와 분으로 적는다', () => {
    expect(taskDuration(1677)).toBe('27m 57s')
    expect(taskDuration(3900)).toBe('1h 05m')
    expect(taskDuration(42)).toBe('42s')
  })
})

describe('solveCellOf', () => {
  it('평균과 최소 – 최대를 준다', () => {
    expect(solveCellOf(stat('a'), 'cost')).toEqual({ avg: '$0.200', range: '$0.100 – $0.300' })
    expect(solveCellOf(stat('a'), 'time')).toEqual({ avg: '10m 00s', range: '5m 00s – 15m 00s' })
  })

  it('풀지 못했으면 해결 기록 없음, 비용이 없으면 비용 기록 없음', () => {
    expect(solveCellOf(stat('a', { solved: 0 }), 'cost')).toEqual({
      empty: tr('datasets.format.noSolve'),
    })
    expect(solveCellOf(undefined, 'time')).toEqual({ empty: tr('datasets.format.noSolve') })
    expect(solveCellOf(stat('a', { solve_cost: null }), 'cost')).toEqual({
      empty: tr('datasets.format.noCost'),
    })
  })
})

describe('sortTasks', () => {
  const tasks = [{ name: 'c' }, { name: 'a' }, { name: 'b' }, { name: 'd' }]
  const stats = new Map([
    ['a', stat('a', { solved: 1, solve_time: { avg: 100, min: 100, max: 100, count: 1 } })],
    ['b', stat('b', { solved: 3, solve_time: { avg: 900, min: 900, max: 900, count: 1 } })],
    ['c', stat('c', { solved: 0, solve_time: null, solve_cost: null })],
  ])

  it('Longest solve time 은 긴 순이고 기록 없는 task 는 뒤로 간다', () => {
    expect(sortTasks(tasks, stats, 'time').map((t) => t.name)).toEqual(['b', 'a', 'c', 'd'])
  })

  it('Lowest resolved 는 낮은 순이고 기록 없는 task 는 뒤로 간다', () => {
    expect(sortTasks(tasks, stats, 'resolved').map((t) => t.name)).toEqual(['c', 'a', 'b', 'd'])
  })
})

describe('duplicateName', () => {
  it('-copy 가 있으면 -copy2, -copy3 순으로 비어 있는 이름을 고른다', () => {
    expect(duplicateName('easy', ['easy'])).toBe('easy-copy')
    expect(duplicateName('easy', ['easy', 'easy-copy', 'easy-copy2'])).toBe('easy-copy3')
  })
})

describe('datasetNetworkText', () => {
  const task = (network_mode: string | null) => ({
    name: 'x',
    difficulty: null,
    category: null,
    network_mode,
    environment: null,
  })
  it('읽지 못했으면 미확인, 제한이 없으면 All public, 있으면 수', () => {
    expect(datasetNetworkText([task(null)])).toBe(tr('datasets.format.networkUnknown'))
    expect(datasetNetworkText([task('public')])).toBe('All public')
    expect(datasetNetworkText([task('public'), task('no-network')])).toBe('No network 1 / 2')
  })
})
