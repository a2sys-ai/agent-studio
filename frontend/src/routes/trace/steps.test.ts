import { describe, expect, it } from 'vitest'

import { callMarks, commandOf, replyOf, stepsOf } from '@/routes/trace/steps'
import { makeSpan } from '@/test/trace'

const at = (step_id: number) => ({ part: 0, step_id })
const origin = { run_id: 'orig', trial: 't' }

describe('stepsOf', () => {
  it('모델 응답과 그 응답이 낸 도구 호출을 스텝 번호로 묶는다', () => {
    const steps = stepsOf([
      makeSpan({ span_id: 'turn', kind: 'turn' }),
      makeSpan({ span_id: 'llm2', step: at(2) }),
      makeSpan({ span_id: 'tool2', kind: 'tool', step: at(2), input: { command: 'ls' } }),
      makeSpan({ span_id: 'llm1', step: at(1) }),
      makeSpan({ span_id: 'sub', kind: 'llm' }),
    ])

    // Spans without a step slot (turn, sub-agent) are left out.
    expect(steps.map((step) => [step.point.step_id, step.llm?.span_id, step.tools.length])).toEqual(
      [
        [1, 'llm1', 0],
        [2, 'llm2', 1],
      ],
    )
  })

  it('fork 가 지점에서 쓴 값은 원래 호출을 대신하고, 더한 메시지는 지점 스텝에 붙는다', () => {
    const steps = stepsOf(
      [
        makeSpan({ span_id: 'llm2', step: at(2), inherited_from: origin }),
        makeSpan({ span_id: 'tool2', kind: 'tool', step: at(2), inherited_from: origin }),
        makeSpan({ span_id: 'point', kind: 'tool', step: at(2), fork_point: true }),
        makeSpan({ span_id: 'msg', kind: 'user', fork_point: true, input: '다시 봐' }),
      ],
      at(2),
    )

    expect(steps).toHaveLength(1)
    expect(steps[0].tools.map((tool) => tool.span_id)).toEqual(['point'])
    expect(steps[0].edited).toBe(true)
    expect(steps[0].inherited).toBe(true)
    expect(steps[0].message?.span_id).toBe('msg')
  })

  it('span 변환이 올린 지점 다음 user span 은 더한 메시지이고, 다른 user, system span 은 스텝이 아니다', () => {
    const steps = stepsOf(
      [
        makeSpan({ span_id: 'llm2', step: at(2), inherited_from: origin }),
        makeSpan({ span_id: 'sys1', kind: 'system', step: at(1), inherited_from: origin }),
        makeSpan({ span_id: 'user1', kind: 'user', step: at(1), inherited_from: origin }),
        makeSpan({ span_id: 'later', kind: 'user', step: at(5), input: '요약 뒤 넘김' }),
        makeSpan({ span_id: 'msg', kind: 'user', step: at(3), input: '다시 봐' }),
        makeSpan({ span_id: 'llm4', step: at(4) }),
      ],
      at(2),
    )

    expect(steps.map((step) => [step.point.step_id, step.message?.span_id ?? null])).toEqual([
      [2, 'msg'],
      [4, null],
    ])
  })
})

describe('callMarks', () => {
  const tool = (span_id: string, command: string, output: string) =>
    makeSpan({ span_id, kind: 'tool', input: { command }, output })

  it('같은 명령과 결과는 흐리게, 명령만 같으면 결과 다름, 없는 호출은 이쪽에만이다', () => {
    const mine = [tool('a', 'ls', 'x'), tool('b', 'pytest', '1 failed'), tool('c', 'make', 'ok')]
    const other = [tool('d', 'ls', 'x'), tool('e', 'pytest', '3 passed')]

    const marks = callMarks(mine, other)

    expect(mine.map((one) => marks.get(one))).toEqual(['common', 'diffout', 'uniq'])
  })

  it('호출 횟수가 다르면 남는 만큼 이쪽에만이다', () => {
    const mine = [tool('a', 'ls', 'x'), tool('b', 'ls', 'x')]
    const marks = callMarks(mine, [tool('c', 'ls', 'x')])

    expect(mine.map((one) => marks.get(one))).toEqual(['common', 'uniq'])
  })
})

describe('commandOf, replyOf', () => {
  it('셸 도구는 인자의 명령 하나가 곧 호출이고, 그 밖은 인자 JSON 이다', () => {
    expect(commandOf(makeSpan({ span_id: 'a', kind: 'tool', input: { command: 'ls -la' } }))).toBe(
      'ls -la',
    )
    expect(commandOf(makeSpan({ span_id: 'b', kind: 'tool', input: { path: 'a', n: 1 } }))).toBe(
      '{"path":"a","n":1}',
    )
  })

  it('keystrokes 에 duration 같은 숫자 인자가 딸려도 명령 글이 곧 호출이다', () => {
    const tool = (input: unknown) => makeSpan({ span_id: 'a', kind: 'tool', input })

    expect(commandOf(tool({ keystrokes: 'ls -la /app\n', duration: 0.1 }))).toBe('ls -la /app\n')
    expect(commandOf(tool('{"keystrokes":"make\\n","duration":2}'))).toBe('make\n')
    // With two text arguments, which one is the command is unknown, so it stays JSON.
    expect(commandOf(tool({ command: 'ls', cwd: '/app' }))).toBe('{"command":"ls","cwd":"/app"}')
  })

  it('모델 응답은 메시지의 content 를 읽는다', () => {
    expect(
      replyOf(makeSpan({ span_id: 'a', output: { role: 'assistant', content: '고친다' } })),
    ).toBe('고친다')
    expect(replyOf(makeSpan({ span_id: 'b', output: 'plain' }))).toBe('plain')
    // The ATIF projection puts text in the message field when reasoning exists; the text, not the
    // reasoning, is the response.
    expect(
      replyOf(makeSpan({ span_id: 'c', output: { message: '고친다', reasoning: '먼저 읽는다' } })),
    ).toBe('고친다')
    expect(replyOf(makeSpan({ span_id: 'd', output: null }))).toBe('')
  })
})
