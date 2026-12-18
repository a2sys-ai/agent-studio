import { describe, expect, it } from 'vitest'

import { ACCURACY, ALGOTUNE, REVIEWBENCH, SLDBENCH } from '@/test/scoring'
import {
  agentRefOf,
  compact,
  costOf,
  gradedOf,
  normalizeTag,
  priceOf,
  scoreOf,
  scorePointsTextOf,
  scoreUnitOf,
  shortStamp,
  taskTotalOf,
  stageTimeOf,
} from '@/routes/runs/format'
import { makeRun } from '@/test/runs'
import { tr } from '@/test/tr'

describe('costOf', () => {
  it('센트까지는 두 자리로 둔다', () => {
    expect(costOf(0)).toBe('$0.00')
    expect(costOf(1.83)).toBe('$1.83')
    expect(costOf(0.1)).toBe('$0.10')
  })

  it('센트 아래 값은 가진 자리를 다 보여 준다', () => {
    // Cutting at two digits would give $0.00, indistinguishable from free.
    expect(costOf(0.004312)).toBe('$0.004312')
    // Cutting at the sixth digit would give $0.000055, losing the last two digits.
    expect(costOf(0.00005475)).toBe('$0.00005475')
    expect(costOf(5.475e-9)).toBe('$0.000000005475')
  })

  it('합에서 생긴 부동소수 꼬리는 적지 않는다', () => {
    // 0.1 + 0.2 is 0.30000000000000004 as a double; writing all those digits is unreadable.
    expect(costOf(0.1 + 0.2)).toBe('$0.30')
  })
})

describe('priceOf', () => {
  const model = (input: number | null, output: number | null) => ({
    id: 'm',
    prompt_usd_per_million: input,
    completion_usd_per_million: output,
  })

  it('입력과 출력 단가를 백만 토큰당으로 나란히 적는다', () => {
    expect(priceOf(model(0.15, 0.6))).toBe('$0.15 / $0.60 /1M')
    expect(priceOf(model(0, 0))).toBe('$0.00 / $0.00 /1M')
  })

  it('센트 아래 단가를 깎지 않는다', () => {
    expect(priceOf(model(0.006, 6.8))).toBe('$0.006 / $6.80 /1M')
    // Per-token prices the server multiplies by 1M carry tails like 0.049999999999999996.
    expect(priceOf(model(0.00000005 * 1_000_000, 0.0000002 * 1_000_000))).toBe('$0.05 / $0.20 /1M')
  })

  it('둘 중 하나라도 없으면 대시 한 글자다', () => {
    expect(priceOf(model(null, 0.6))).toBe('–')
    expect(priceOf(model(0.15, null))).toBe('–')
  })

  it('음수 단가는 가격 없음으로 적는다', () => {
    // OpenRouter 는 고른 모델에 따라 값이 달라지는 auto 계열의 토큰당 단가를 -1 로 준다.
    expect(priceOf(model(-1_000_000, -1_000_000))).toBe('–')
    expect(priceOf(model(0.15, -1_000_000))).toBe('–')
  })
})

describe('compact', () => {
  it('1M 부터 소수 둘째 자리 M 이다', () => {
    expect(compact(2_470_000)).toBe('2.47M')
    expect(compact(1_000_000)).toBe('1.00M')
  })

  it('1만부터 정수 K, 1천부터 소수 첫째 자리 K, 그 아래는 그대로다', () => {
    expect(compact(256_000)).toBe('256K')
    expect(compact(136_415)).toBe('136K')
    expect(compact(2_104)).toBe('2.1K')
    expect(compact(812)).toBe('812')
    expect(compact(0)).toBe('0')
  })

  it('반올림하면 1000K 가 되는 값은 M 으로 올린다', () => {
    expect(compact(999_600)).toBe('1.00M')
    expect(compact(999_400)).toBe('999K')
  })

  it('반올림하면 10.0K 가 되는 값은 정수 K 로 올린다', () => {
    expect(compact(9_960)).toBe('10K')
    expect(compact(9_999)).toBe('10K')
    expect(compact(9_940)).toBe('9.9K')
  })
})

describe('scoreOf', () => {
  it('분모는 채점된 수가 아니라 돌리려 한 수다', () => {
    // A run submitted with 6 tasks that stopped with only 3 graded.
    const partial = makeRun({
      run_id: 'run-partial',
      resolved: 3,
      done: 3,
      task_names: ['a', 'b', 'c', 'd', 'e', 'f'],
    })

    expect(taskTotalOf(partial)).toBe(6)
    expect(scoreOf(partial)).toBe('50.0%')
  })

  it('끝까지 돈 실행은 값이 그대로다', () => {
    const full = makeRun({
      run_id: 'run-full',
      resolved: 4,
      done: 6,
      task_names: ['a', 'b', 'c', 'd', 'e', 'f'],
    })

    expect(scoreOf(full)).toBe('66.7%')
  })

  it('돌리려 한 수를 모르면 채점된 수로 물러선다', () => {
    // History from a manifest and runs submitted before that column.
    const unknown = makeRun({ run_id: 'run-old', resolved: 3, done: 3, task_names: null })

    expect(taskTotalOf(unknown)).toBe(3)
    expect(scoreOf(unknown)).toBe('100.0%')
  })

  it('평균으로 점수를 내는 실행은 통과 수 대신 reward 합을 분자로 쓴다', () => {
    // With continuous rewards like F1, the pass count is nearly 0.
    const mean = makeRun({
      run_id: 'run-mean',
      benchmark: 'reviewbench',
      mean_scored: true,
      resolved: 0,
      reward_sum: 2.4,
      done: 4,
      task_names: ['a', 'b', 'c', 'd'],
    })

    expect(scoreOf(mean)).toBe('60.0%')
    expect(scorePointsTextOf(mean)).toBe('2.40')
    expect(scoreUnitOf(mean)).toBe(tr('runs.format.rewardSum'))
    // When the sum is empty for lack of finalization, the numerator falls back to the pass count
    // and the unit follows it.
    const unsettled = { ...mean, reward_sum: null }
    expect(scorePointsTextOf(unsettled)).toBe('0')
    expect(scoreUnitOf(unsettled)).toBe('resolved')
  })

  it('목록 밖 task 가 돈 실행도 채점된 수로 물러선다', () => {
    // Insisting on the denominator would push the ratio over 100%.
    const extra = makeRun({ run_id: 'run-extra', resolved: 4, done: 4, task_names: ['a', 'b'] })

    expect(taskTotalOf(extra)).toBe(4)
    expect(scoreOf(extra)).toBe('100.0%')
  })

  it('채점이 하나도 없으면 비율이 성립하지 않는다', () => {
    const queued = makeRun({
      run_id: 'run-queued',
      status: 'queued',
      resolved: 0,
      done: 0,
      task_names: ['a', 'b'],
    })

    expect(scoreOf(queued)).toBe('—')
  })
})

describe('agentRefOf', () => {
  it('브랜치나 판번호가 있으면 그것을 합쳐 낸다', () => {
    expect(agentRefOf(makeRun({ run_id: 'r1', agent: 'proto', agent_ref: 'main' }))).toBe(
      'proto @ main',
    )
    expect(agentRefOf(makeRun({ run_id: 'r2', agent: 'mini-swe', agent_ref: '1.14.0' }))).toBe(
      'mini-swe @ 1.14.0',
    )
  })

  it('판본 축이 없는 실행은 " @ " 로 끝나지 않는다', () => {
    // `agent_ref` of runtimes taking neither repo nor version number is an empty string
    // (`start_run` in backend services/runs.py).
    expect(agentRefOf(makeRun({ run_id: 'r3', agent: 'terminus-2', agent_ref: '' }))).toBe(
      'terminus-2',
    )
  })

  it('등록된 Agent 의 이름이 있으면 그 이름을 쓴다', () => {
    const run = makeRun({ run_id: 'r4', agent: 'proto', agent_name: '사내 기준선', agent_ref: '' })
    expect(agentRefOf(run)).toBe('사내 기준선')
  })
})

describe('normalizeTag', () => {
  it('Python str.split() 과 같은 문자를 공백으로 본다', () => {
    expect(normalizeTag('Rate  Limit')).toBe('rate-limit')
    // JS `\s` treats U+FEFF as whitespace but Python does not.
    expect(normalizeTag('a\ufeffb')).toBe('a\ufeffb')
    expect(normalizeTag('a\u0085b\u001fc')).toBe('a-b-c')
  })
})

describe('stageTimeOf', () => {
  it('uses wall-clock time and freezes a finished stage', () => {
    const stage = {
      startedAt: '2026-10-09T00:00:00Z',
      finishedAt: '2026-10-09T00:01:10Z',
      running: true,
      now: Date.parse('2026-10-09T00:03:00Z'),
    }
    expect(stageTimeOf(stage)).toBe('1m 10s')
    expect(stageTimeOf({ ...stage, finishedAt: null })).toBe('3m 00s')
    expect(stageTimeOf({ ...stage, finishedAt: null, running: false })).toBe(
      tr('runs.format.noEndTime'),
    )
    expect(stageTimeOf({ ...stage, startedAt: null })).toBe(tr('runs.format.noRecord'))
  })
})

describe('gradedOf', () => {
  it('연속 점수는 데이터셋 단위로 적고 범위 안 위치로 세 단계 색을 칠한다', () => {
    expect(gradedOf(0.8, false, REVIEWBENCH)).toEqual({ status: 'reward 80.0', tone: 'good' })
    expect(gradedOf(0.5, false, REVIEWBENCH)).toEqual({ status: 'reward 50.0', tone: 'part' })
    expect(gradedOf(0.2, false, REVIEWBENCH)).toEqual({ status: 'reward 20.0', tone: 'crit' })
  })

  it('상한이 없는 algotune 은 배수로 적고 막대 상한(4×)까지를 범위로 본다', () => {
    // 1× is a wrong or slow solution, so it is not colored as passed.
    expect(gradedOf(1, true, ALGOTUNE)).toEqual({ status: 'reward 1.00×', tone: 'crit' })
    expect(gradedOf(3.5, false, ALGOTUNE)).toEqual({ status: 'reward 3.50×', tone: 'good' })
  })

  it('-1 ~ 1 인 sldbench 는 음수도 그대로 적고 0 은 가운데 색이다', () => {
    expect(gradedOf(-0.4, false, SLDBENCH)).toEqual({ status: 'reward -0.40', tone: 'crit' })
    expect(gradedOf(0, false, SLDBENCH)).toEqual({ status: 'reward 0.00', tone: 'part' })
  })

  it('통과율 실행은 reward 와 상관없이 통과 여부로 적는다', () => {
    expect(gradedOf(0.5, true, ACCURACY)).toEqual({ status: 'resolved', tone: 'good' })
    expect(gradedOf(0.5, false, ACCURACY)).toEqual({ status: 'failed', tone: 'crit' })
  })
})

describe('shortStamp', () => {
  it('월/일 시:분 을 슬래시와 두 자리로 적는다', () => {
    expect(shortStamp(new Date(2026, 8, 4, 9, 3))).toBe('09/04 09:03')
    expect(shortStamp(new Date(2026, 10, 25, 23, 59))).toBe('11/25 23:59')
  })
})
