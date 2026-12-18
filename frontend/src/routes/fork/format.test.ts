import { describe, expect, it } from 'vitest'

import type { Rollout, RolloutStep } from '@/api/queries/rollouts'
import i18n from '@/i18n'
import {
  callEdited,
  EMPTY_DRAFT,
  kindLabelOf,
  kindsOf,
  problemPathOf,
  toForkRequest,
  withKind,
  withTarget,
  type ForkDraft,
} from '@/routes/fork/format'
import { tr } from '@/test/tr'

const POINT = { part: 0, step_id: 7 }

/** A step pairing results with each call, like mini-swe-agent. */
const PAIRED: RolloutStep = {
  part: 0,
  step_id: 7,
  source: 'agent',
  message: 'run the tests',
  tool_calls: [
    { tool_call_id: 'call_1', function_name: 'bash', arguments: { command: 'pytest -x' } },
  ],
  results: [{ call_id: 'call_1', content: '1 failed' }],
  copied: false,
}

/**
 * A step leaving one screen for several commands, like terminus-2; which call a result belongs to
 * is unknown.
 */
const SCREEN: RolloutStep = {
  ...PAIRED,
  tool_calls: [
    { tool_call_id: 'call_7_1', function_name: 'bash_command', arguments: { keystrokes: 'ls\n' } },
    { tool_call_id: 'call_7_2', function_name: 'bash_command', arguments: { keystrokes: 'pwd\n' } },
  ],
  results: [{ call_id: null, content: '$ ls\nREADME.md\n$ pwd\n/app' }],
}

function tool(step: RolloutStep, extra: Partial<ForkDraft> = {}) {
  return { ...withKind(step, EMPTY_DRAFT, 'tool'), ...extra }
}

describe('toForkRequest', () => {
  it('그대로 이어 가면 바꾸기가 없다', () => {
    expect(toForkRequest(PAIRED, POINT, EMPTY_DRAFT)).toEqual({
      request: {
        forked_from: { part: 0, step_id: 7 },
        edits: [],
        overrides: { model: null, agent: null },
        replay: { strict: false },
      },
    })
  })

  it('tool 바꾸기를 고르면 첫 호출의 원래 인자와 결과로 두 칸을 채운다', () => {
    const picked = tool(PAIRED)

    expect(picked.target).toBe('call_1')
    expect(JSON.parse(picked.call)).toEqual({ command: 'pytest -x' })
    expect(picked.result).toBe('1 failed')
  })

  it('결과만 고치면 그 호출의 결과를 새 글로 바꾼다', () => {
    expect(toForkRequest(PAIRED, POINT, tool(PAIRED, { result: '3 passed' }))).toMatchObject({
      request: {
        edits: [{ type: 'edit_tool_result', tool_call_id: 'call_1', replacement: '3 passed' }],
      },
    })
  })

  it('호출 구분이 없는 스텝 결과는 tool_call_id 없이 바꾼다', () => {
    const picked = tool(SCREEN)

    expect(picked.result).toBe('$ ls\nREADME.md\n$ pwd\n/app')
    expect(toForkRequest(SCREEN, POINT, { ...picked, result: 'ok' })).toMatchObject({
      request: { edits: [{ type: 'edit_tool_result', tool_call_id: null, replacement: 'ok' }] },
    })
  })

  it('짝지어진 결과가 없는 호출의 결과는 그 호출의 id 로 바꾼다', () => {
    // With tool_call_id null the server changes the step-level result. In a step where another
    // call's result is left unpaired, that result changes.
    const unpaired: RolloutStep = {
      ...PAIRED,
      tool_calls: [
        ...PAIRED.tool_calls,
        { tool_call_id: 'call_2', function_name: 'bash', arguments: { command: 'ls' } },
      ],
      results: [
        { call_id: 'call_1', content: '1 failed' },
        { call_id: null, content: 'README.md' },
      ],
    }
    const picked = withTarget(unpaired, tool(unpaired), 'call_2')

    expect(picked.result).toBe('')
    expect(toForkRequest(unpaired, POINT, { ...picked, result: 'ok' })).toMatchObject({
      request: { edits: [{ type: 'edit_tool_result', tool_call_id: 'call_2', replacement: 'ok' }] },
    })
  })

  it('호출을 고치면 결과 칸은 보지 않고 JSON 인자를 그 호출의 함수 이름으로 낸다', () => {
    const picked = tool(PAIRED, { call: '{"command": "make test"}', result: 'ignored' })

    expect(callEdited(PAIRED, picked)).toBe(true)
    expect(toForkRequest(PAIRED, POINT, picked)).toMatchObject({
      request: {
        edits: [
          {
            type: 'edit_tool_call',
            tool_call_id: 'call_1',
            replacement: { function_name: 'bash', arguments: { command: 'make test' } },
          },
        ],
      },
    })
  })

  it('호출과 결과를 둘 다 그대로 두면 거절한다', () => {
    expect(toForkRequest(PAIRED, POINT, tool(PAIRED))).toEqual({
      error: tr('fork.format.nothingEdited'),
    })
  })

  it('바꿀 호출을 고르지 않으면 거절한다', () => {
    expect(toForkRequest(PAIRED, POINT, tool(PAIRED, { target: '' }))).toEqual({
      error: tr('fork.format.targetRequired'),
    })
  })

  it.each([['not json'], ['[1, 2]'], ['"text"']])(
    'JSON 객체가 아닌 인자 %s 는 거절한다',
    (call) => {
      expect(toForkRequest(PAIRED, POINT, tool(PAIRED, { call }))).toEqual({
        error: tr('fork.format.callNotObject'),
      })
    },
  )

  it('빈 메시지는 더하지 않는다', () => {
    const picked = { ...withKind(PAIRED, EMPTY_DRAFT, 'append_user_message'), message: '  ' }

    expect(toForkRequest(PAIRED, POINT, picked)).toEqual({
      error: tr('fork.format.messageRequired'),
    })
  })

  it('모델과 strict 를 덮어쓴다', () => {
    const built = toForkRequest(PAIRED, POINT, {
      ...EMPTY_DRAFT,
      model: ' openrouter/x/y ',
      strict: true,
    })

    expect(built).toMatchObject({
      request: { overrides: { model: 'openrouter/x/y' }, replay: { strict: true } },
    })
  })
})

describe('withTarget', () => {
  it('대상을 바꾸면 그 호출의 원래 인자로 칸을 다시 채운다', () => {
    const picked = withTarget(SCREEN, tool(SCREEN), 'call_7_2')

    expect(JSON.parse(picked.call)).toEqual({ keystrokes: 'pwd\n' })
    expect(picked.result).toBe('$ ls\nREADME.md\n$ pwd\n/app')
  })
})

describe('kindsOf', () => {
  it('호출이 없는 스텝에서는 tool 을 바꿀 수 없다', () => {
    const plain = { ...PAIRED, tool_calls: [], results: [] }

    expect(kindsOf(plain)).toEqual(['none', 'append_user_message'])
    expect(kindsOf(PAIRED)).toEqual(['none', 'tool', 'append_user_message'])
  })
})

describe('problemPathOf', () => {
  const place = { experiment_id: 'e1', variant_id: 'v1' }

  it('실험과 묶음을 모르면 옛 문제 주소를 준다', () => {
    const rollout = {
      forked_from: null,
      labels: { 'studio.run': 'r1', 'studio.task': 'tb/fix-git' },
    } as unknown as Rollout

    expect(problemPathOf(rollout)).toBe('/runs/r1/problems/tb%2Ffix-git')
    expect(problemPathOf({ labels: {} } as unknown as Rollout)).toBeNull()
  })

  it('원래 trial 의 rollout 은 그 반복의 문제 화면, fork 의 rollout 은 Fork 화면이다', () => {
    const trial = {
      forked_from: null,
      labels: { 'studio.run': 'r1', 'studio.task': 'tb/fix-git', 'studio.trial': 't' },
    } as unknown as Rollout
    const fork = {
      forked_from: { rollout_id: 'x', part: 0, step_id: 2 },
      labels: { 'studio.run': 'f1', 'studio.task': 'tb/fix-git', 'studio.trial': 't2' },
    } as unknown as Rollout

    expect(problemPathOf(trial, place)).toBe(
      '/experiments/e1/runs/v1/repeats/r1/problems/tb%2Ffix-git',
    )
    expect(problemPathOf(fork, place)).toBe('/experiments/e1/forks/f1')
  })
})

describe('kindLabelOf', () => {
  it('바꾸기 종류를 화면 폭에 맞는 짧은 이름으로 옮긴다', () => {
    expect(kindLabelOf('append_user_message+override_model')).toBe('메시지+모델')
    expect(kindLabelOf(null)).toBe(tr('fork.format.kindNone'))
    expect(kindLabelOf('edit_tool_result')).toBe(tr('fork.format.kindResult'))
    expect(kindLabelOf('something_new')).toBe('something_new')
  })
})

describe('fork text', () => {
  it('follows the language the user picks', async () => {
    await i18n.changeLanguage('en')
    try {
      expect(kindLabelOf('append_user_message+override_model')).toBe('Message+Model')
      expect(toForkRequest(PAIRED, POINT, withKind(PAIRED, EMPTY_DRAFT, 'tool'))).toEqual({
        error: 'Edit either the call or the result. To change nothing, choose "Unchanged".',
      })
    } finally {
      await i18n.changeLanguage('ko')
    }
  })
})
