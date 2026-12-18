import { describe, expect, it } from 'vitest'

import { traceModel } from '@/routes/trace/format'
import { bodyText, diffBodies, splitRows, addedMessages } from '@/routes/trace/spanDiff'
import { makeSpan } from '@/test/trace'

describe('bodyText', () => {
  it('keeps strings as they are and sorts object keys', () => {
    expect(bodyText('ls -la')).toBe('ls -la')
    expect(bodyText({ b: 1, a: [2, 1] })).toBe('{\n  "a": [\n    2,\n    1\n  ],\n  "b": 1\n}')
    expect(bodyText(null)).toBe('')
  })
})

describe('diffBodies', () => {
  it('marks only the lines that differ', () => {
    const lines =
      diffBodies({ path: 'validators.py', old: 'x' }, { old: 'x', path: 'forms.py' }) ?? []

    expect(
      lines.filter((line) => line.change !== 'same').map(({ text, change }) => ({ text, change })),
    ).toEqual([
      { text: '  "path": "validators.py"', change: 'removed' },
      { text: '  "path": "forms.py"', change: 'added' },
    ])
    expect(lines.filter((line) => line.change === 'same').map((line) => line.text)).toContain(
      '  "old": "x",',
    )
  })
})

describe('diffBodies words', () => {
  it('marks the changed words inside a replaced line', () => {
    const lines =
      diffBodies('a\nleft unverified. Working\nb', 'a\nleft unverified. --- Working\nb') ?? []

    expect(lines.find((line) => line.change === 'removed')?.words).toEqual([
      { text: 'left unverified. ', changed: false },
      { text: 'Working', changed: false },
    ])
    expect(lines.find((line) => line.change === 'added')?.words).toEqual([
      { text: 'left unverified. ', changed: false },
      { text: '--- ', changed: true },
      { text: 'Working', changed: false },
    ])
  })

  it('colors whole lines when the paired lines differ in too many words', () => {
    const words = (prefix: string) =>
      Array.from({ length: 300 }, (_, index) => `${prefix}${index}`).join(' ')
    const lines = diffBodies(`a\n${words('x')}\nb`, `a\n${words('y')}\nb`) ?? []

    expect(lines.filter((line) => line.change !== 'same').map((line) => line.words)).toEqual([
      undefined,
      undefined,
    ])
  })

  it('leaves a line without a counterpart unmarked', () => {
    const lines = diffBodies('a\nb', 'a\nx\nb') ?? []

    expect(lines.find((line) => line.change === 'added')?.words).toBeUndefined()
  })
})

describe('diffBodies limit', () => {
  it('gives up on bodies that differ almost everywhere', () => {
    expect(diffBodies('a\n'.repeat(6000), 'b\n'.repeat(6000))).toBeNull()
  })
})

describe('splitRows', () => {
  it('keeps unchanged lines on the same row around an insertion', () => {
    const rows = splitRows(diffBodies('a\nb', 'a\nx\nb') ?? [])

    expect(rows.map((row) => [row.left?.text ?? null, row.right?.text ?? null])).toEqual([
      ['a', 'a'],
      [null, 'x'],
      ['b', 'b'],
    ])
  })

  it('pairs a replaced line with its replacement', () => {
    const rows = splitRows(diffBodies('a\nold\nb', 'a\nnew\nb') ?? [])

    expect(rows.map((row) => [row.left?.text ?? null, row.right?.text ?? null])).toEqual([
      ['a', 'a'],
      ['old', 'new'],
      ['b', 'b'],
    ])
  })
})

describe('addedMessages', () => {
  const system = { role: 'system', content: 'agent' }
  const user = { role: 'user', content: 'task' }
  const reply = { role: 'assistant', content: 'ls' }
  const result = { role: 'tool', content: 'a.py' }
  const first = makeSpan({ span_id: 'l1', start: 1, input: [system, user] })
  const tool = makeSpan({ span_id: 't1', kind: 'tool', start: 2, input: { cmd: 'ls' } })
  const second = makeSpan({ span_id: 'l2', start: 3, input: [system, user, reply, result] })

  const model = traceModel([first, tool, second])

  it('keeps only the messages added since the previous llm span', () => {
    expect(addedMessages(second, model)).toEqual([reply, result])
  })

  // A fork trial's model lacks the inherited calls, so its first call's overlap is unknown.
  it('gives up on the first llm span, which has no call to compare with', () => {
    expect(addedMessages(first, model)).toBeNull()
  })

  it('gives up on a cut input, since the same message may be cut differently in each call', () => {
    const cut = { ...second, input_truncated: true }

    expect(addedMessages(cut, traceModel([first, tool, cut]))).toBeNull()
  })

  it('gives up when the previous call was cut, even if this one was fetched whole', () => {
    const cutBefore = { ...first, input_truncated: true }

    expect(addedMessages(second, traceModel([cutBefore, tool, second]))).toBeNull()
  })

  it('keeps what follows the shared start when the conversation was rewritten', () => {
    const rewritten = makeSpan({ span_id: 'l2', start: 3, input: [system, reply] })

    expect(addedMessages(rewritten, traceModel([first, rewritten]))).toEqual([reply])
  })

  it('gives up on spans whose input is not a message list', () => {
    const text = makeSpan({ span_id: 'l3', start: 3, input: '[{"role": "sys' })

    expect(addedMessages(tool, model)).toBeNull()
    expect(addedMessages(text, traceModel([first, text]))).toBeNull()
  })
})
