import { describe, expect, it } from 'vitest'

import i18n from '@/i18n'
import { DUPLICATE_NAME, UNFINISHED_RUNS } from '@/routes/experiments/messages'

describe('experiment messages', () => {
  it('follow the language the user picks', async () => {
    await i18n.changeLanguage('en')
    expect(DUPLICATE_NAME).toBe('An Experiment with the same name already exists.')
    expect(UNFINISHED_RUNS).toBe('Some runs have not finished. Stop the runs first.')

    await i18n.changeLanguage('ko')
    expect(DUPLICATE_NAME).toBe('같은 이름의 Experiment가 있습니다.')
    expect(UNFINISHED_RUNS).toBe('완료되지 않은 실행이 있습니다. 실행을 먼저 중지하세요.')
  })
})
