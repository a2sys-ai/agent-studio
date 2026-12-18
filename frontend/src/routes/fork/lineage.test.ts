import { describe, expect, it } from 'vitest'

import type { Rollout } from '@/api/queries/rollouts'
import { forkResultOf } from '@/routes/fork/lineage'
import { ACCURACY, ALGOTUNE, REVIEWBENCH } from '@/test/scoring'

const fork = (status: Rollout['status'], reward: number | null) =>
  ({ status, reward }) as unknown as Rollout

describe('forkResultOf', () => {
  it.each([
    ['끝나지 않은 fork 는 롤아웃 상태', fork('running', null), REVIEWBENCH, 'running', 'primary'],
    ['줄 선 fork 도 롤아웃 상태', fork('queued', null), REVIEWBENCH, 'queued', 'warn'],
    ['실패한 fork 는 failed', fork('failed', null), REVIEWBENCH, 'failed', 'crit'],
    ['끝났지만 reward 가 없으면 failed', fork('completed', null), REVIEWBENCH, 'failed', 'crit'],
    ['통과율은 통과 기준 이상이 resolved', fork('completed', 1), ACCURACY, 'resolved', 'good'],
    ['통과율은 통과 기준 미만이 failed', fork('completed', 0), ACCURACY, 'failed', 'crit'],
    ['점수 설정을 모르면 1 을 통과로 본다', fork('completed', 1), undefined, 'resolved', 'good'],
    ['점수 설정을 모르면 1 미만은 failed', fork('completed', 0.5), null, 'failed', 'crit'],
    [
      '연속 점수는 reward 값, 높으면 초록',
      fork('completed', 0.9),
      REVIEWBENCH,
      'reward 90.0',
      'good',
    ],
    ['연속 점수의 가운데는 주황', fork('completed', 0.5), REVIEWBENCH, 'reward 50.0', 'warn'],
    ['연속 점수가 낮으면 빨강', fork('completed', 0.1), REVIEWBENCH, 'reward 10.0', 'crit'],
    [
      '통과 기준이 없는 배수는 1× 도 통과가 아니다',
      fork('completed', 1),
      ALGOTUNE,
      'reward 1.00×',
      'crit',
    ],
  ])('%s', (_, rollout, scoring, label, tone) => {
    expect(forkResultOf(rollout, scoring)).toEqual({ label, tone })
  })
})
