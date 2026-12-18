import { diffLines, diffWordsWithSpace } from 'diff'

import type { SpanNode } from '@/api/queries/runs'
import type { TraceModel } from '@/routes/trace/format'

export type DiffWord = { text: string; changed: boolean }
/** `words` is set only when a removed line is paired with an added line */
export type DiffLine = { text: string; change: 'same' | 'removed' | 'added'; words?: DiffWord[] }
export type SplitRow = { left: DiffLine | null; right: DiffLine | null }

/** Cap on changed lines. Uncapped, diffing two wholly different 6,000-line bodies took 9 s. */
export const MAX_EDIT_LENGTH = 2000

/** Sorts object keys only. Array order and values stay, so real differences are not hidden. */
function sortedKeys(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortedKeys)
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value)
        .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
        .map(([key, inner]) => [key, sortedKeys(inner)]),
    )
  }
  return value
}

/** Turns a span body into text for a line diff. Strings are kept as they are. */
export function bodyText(value: unknown): string {
  if (value === null || value === undefined) return ''
  return typeof value === 'string' ? value : JSON.stringify(sortedKeys(value), null, 2)
}

/**
 * An llm span's input messages after the part shared with the previous call, split by `carried`
 * like `new N`. null when that is unknown: not a list, a truncated call, or no previous call.
 */
export function addedMessages(span: SpanNode, model: TraceModel): unknown[] | null {
  if (span.kind !== 'llm' || span.input_truncated || !Array.isArray(span.input)) return null
  // Without a previous call, the conversation a fork inherited would count as new messages.
  const previous = model.byId.get(model.carriedFrom.get(span.span_id) ?? '')
  if (!previous || previous.input_truncated) return null
  return span.input.slice(model.carried.get(span.span_id) ?? 0)
}

/** Line diff of two bodies with `before` on the left. null when the change exceeds the cap. */
export function diffBodies(before: unknown, after: unknown): DiffLine[] | null {
  const parts = diffLines(bodyText(before), bodyText(after), { maxEditLength: MAX_EDIT_LENGTH })
  if (!parts) return null
  const lines: DiffLine[] = parts.flatMap((part) =>
    part.value
      .replace(/\n$/, '')
      .split('\n')
      .map((text) => ({
        text,
        change: part.added ? 'added' : part.removed ? 'removed' : 'same',
      })),
  )
  markChangedWords(lines)
  return lines
}

/** Pairs removed and added lines in splitRows order and marks the changed words in each pair. */
function markChangedWords(lines: DiffLine[]) {
  let start = 0
  while (start < lines.length) {
    let middle = start
    while (lines[middle]?.change === 'removed') middle++
    let end = middle
    while (lines[end]?.change === 'added') end++
    for (let index = 0; index < Math.min(middle - start, end - middle); index++) {
      pairWords(lines[start + index], lines[middle + index])
    }
    start = Math.max(end, start + 1)
  }
}

/**
 * Cap on changed words in one line pair; past it the line is colored without word marks.
 * Two different lines of about 30,000 characters took 140 ms per pair at 2,000 and 2.3 ms at 200.
 */
const MAX_WORD_EDIT_LENGTH = 200

function pairWords(removed: DiffLine, added: DiffLine) {
  const parts = diffWordsWithSpace(removed.text, added.text, {
    maxEditLength: MAX_WORD_EDIT_LENGTH,
  })
  if (!parts) return
  removed.words = parts
    .filter((part) => !part.added)
    .map((part) => ({ text: part.value, changed: part.removed }))
  added.words = parts
    .filter((part) => !part.removed)
    .map((part) => ({ text: part.value, changed: part.added }))
}

/**
 * Rows for the split view. Removed and added lines are paired and the shorter side is padded, so
 * unchanged lines share a row.
 */
export function splitRows(lines: DiffLine[]): SplitRow[] {
  const rows: SplitRow[] = []
  let removed: DiffLine[] = []
  let added: DiffLine[] = []
  const flush = () => {
    for (let index = 0; index < Math.max(removed.length, added.length); index++) {
      rows.push({ left: removed[index] ?? null, right: added[index] ?? null })
    }
    removed = []
    added = []
  }
  for (const line of lines) {
    if (line.change === 'removed') {
      if (added.length) flush()
      removed.push(line)
    } else if (line.change === 'added') {
      added.push(line)
    } else {
      flush()
      rows.push({ left: line, right: line })
    }
  }
  flush()
  return rows
}
