import { describe, expect, it } from 'vitest'

import type { Runtime } from '@/api/queries/agents'
import i18n from '@/i18n'
import {
  optionsFor,
  optionValuesOf,
  type OptionField,
} from '@/routes/experiments/AgentOptionsPopover'

const RUNTIME = {
  name: 'claude-code',
  takes_version: true,
  takes_log_level: false,
  options_checked_version: null,
  options: [
    {
      name: 'max_turns',
      type: 'string',
      choices: [],
      numeric: true,
      via_litellm: true,
      default: null,
      since: '1.0.0',
      until: null,
      value_since: {},
    },
  ],
} as unknown as Runtime

const FIELD: OptionField = {
  key: 'max_turns',
  name: 'max_turns',
  group: null,
  type: 'integer',
  choices: [],
  numeric: false,
  viaLitellm: false,
  placeholder: 'Default',
  tip: '',
}

describe('agent option texts', () => {
  it('follow the language the user picks', async () => {
    await i18n.changeLanguage('en')
    expect(optionsFor(RUNTIME, '1.2.0').fields[0].tip).toBe(
      'Accepted versions: from 1.0.0 · Passed to the model through the gateway. Depending on the selected model, the gateway may not pass this option on',
    )
    expect(optionValuesOf([FIELD], { max_turns: '1.5' }).errors.max_turns).toBe('Enter an integer')

    await i18n.changeLanguage('ko')
    expect(optionsFor(RUNTIME, '1.2.0').fields[0].tip).toBe(
      '지원 version: 1.0.0부터 · Gateway를 거쳐 모델에 전달됩니다. 선택한 모델에 따라 gateway가 옵션을 전달하지 않을 수 있습니다',
    )
    expect(optionValuesOf([FIELD], { max_turns: '1.5' }).errors.max_turns).toBe('정수를 입력하세요')
  })
})
