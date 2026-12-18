import { QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import { createElement } from 'react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import i18n from '@/i18n'
import { RunDeleteDialog } from '@/routes/runs/RunDeleteDialog'
import { stageTimeOf } from '@/routes/runs/format'
import { SHARE_BASES, UNRECORDED_LABEL } from '@/routes/runs/modelUsage'
import { scoreTipOf } from '@/routes/runs/scoring'
import { createTestQueryClient } from '@/test/queryClient'
import { makeRepeats, makeRun } from '@/test/runs'
import { ALGOTUNE } from '@/test/scoring'

const noStart = { startedAt: null, finishedAt: null, running: false, now: 0 }

describe('run screen text outside components', () => {
  it('follows the language the user picks', async () => {
    await i18n.changeLanguage('en')
    expect(UNRECORDED_LABEL).toBe('Model not recorded')
    expect(SHARE_BASES.map((basis) => basis.label)).toEqual(['Call count', 'Total tokens'])
    expect(scoreTipOf(ALGOTUNE, null)).toBe('Mean, range 1.00× or more.')
    expect(stageTimeOf(noStart)).toBe('No records')

    await i18n.changeLanguage('ko')
    expect(UNRECORDED_LABEL).toBe('모델 미기록')
    expect(SHARE_BASES.map((basis) => basis.label)).toEqual(['호출 수', '총 token'])
    expect(scoreTipOf(ALGOTUNE, null)).toBe('평균, 범위 1.00× 이상.')
    expect(stageTimeOf(noStart)).toBe('기록 없음')
  })
})

/** The "Deleted" row of the delete confirmation for these repeats and forks. */
function deletedRow(
  repeats: ReturnType<typeof makeRepeats>,
  forks: ReturnType<typeof makeRepeats> = [],
) {
  const { unmount } = render(
    createElement(
      QueryClientProvider,
      { client: createTestQueryClient() },
      createElement(
        MemoryRouter,
        null,
        createElement(RunDeleteDialog, {
          experimentId: 'experiment-1',
          variantId: 'variant-r',
          label: 'r0 baseline',
          repeats,
          forks,
          onClose: () => {},
        }),
      ),
    ),
  )
  const rows = document.querySelectorAll('[data-slot=dialog-impact-row]')
  const text = rows[0]?.textContent ?? ''
  unmount()
  return text
}

describe('run delete confirmation in English', () => {
  it('counts repeats and forks and names unfinished work', async () => {
    await i18n.changeLanguage('en')
    const fork = makeRun({ run_id: 'f', variant_id: 'variant-r' })

    const runningFork = makeRun({ run_id: 'g', variant_id: 'variant-r', status: 'running' })
    const keys = 'DeletedRun records and run-only keys of'

    expect(deletedRow(makeRepeats(1, { run_id: 'r' }))).toBe(`${keys} 1 repeat`)
    expect(deletedRow(makeRepeats(3, { run_id: 'r' }), [fork])).toBe(`${keys} 3 repeats, 1 fork`)
    expect(deletedRow(makeRepeats(2, { run_id: 'r' }), [fork, fork])).toBe(
      `${keys} 2 repeats, 2 forks`,
    )
    expect(deletedRow(makeRepeats(2, { run_id: 'r', status: 'running' }))).toBe(
      `${keys} 2 repeats, jobs in progress`,
    )
    // A running fork alone also counts as unfinished work.
    expect(deletedRow(makeRepeats(2, { run_id: 'r' }), [runningFork])).toBe(
      `${keys} 2 repeats, 1 fork, jobs in progress`,
    )

    await i18n.changeLanguage('ko')
  })
})
