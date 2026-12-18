import { describe, expect, it } from 'vitest'

import { modelBar, UNRECORDED_BAR } from '@/routes/runs/modelUsage'

describe('modelBar', () => {
  it('두 모델을 파랑과 분홍으로 가른다 (#933)', () => {
    const models = ['p0', 'p50']
    expect(modelBar(models, 'p0')).toBe('bg-chart-1')
    expect(modelBar(models, 'p50')).toBe('bg-chart-5')
  })

  it('셋째부터 보라, 주황 순으로 돌려 쓴다', () => {
    const models = ['a', 'b', 'c', 'd', 'e']
    expect(models.map((model) => modelBar(models, model))).toEqual([
      'bg-chart-1',
      'bg-chart-5',
      'bg-chart-4',
      'bg-chart-3',
      'bg-chart-1',
    ])
  })

  it('모르는 모델은 미기록 색이다', () => {
    expect(modelBar(['a', 'b'], null)).toBe(UNRECORDED_BAR)
    expect(modelBar(['a', 'b'], 'z')).toBe(UNRECORDED_BAR)
  })
})
