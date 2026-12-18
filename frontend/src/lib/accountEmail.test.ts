import { describe, expect, it } from 'vitest'

import i18n from '@/i18n'
import { ACCOUNT_EMAIL_TIP } from '@/lib/accountEmail'

describe('ACCOUNT_EMAIL_TIP', () => {
  it('follows the language the user picks', async () => {
    await i18n.changeLanguage('en')
    expect(ACCOUNT_EMAIL_TIP).toBe(
      'Email of the Claude account that issued this credential. Claude Code costs are charged to this account.',
    )

    await i18n.changeLanguage('ko')
    expect(ACCOUNT_EMAIL_TIP).toBe(
      'Credential을 발급한 Claude 계정의 이메일입니다. Claude Code 비용은 해당 계정으로 집계됩니다.',
    )
  })
})
