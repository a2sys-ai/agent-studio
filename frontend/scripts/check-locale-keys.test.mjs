import { describe, expect, it } from 'vitest'

import { LANGUAGES as APP_LANGUAGES } from '@/i18n'

import {
  DEFAULT_DIR,
  findKeyProblems,
  flattenKeys,
  LANGUAGES,
  readLocales,
} from './check-locale-keys.mjs'

describe('flattenKeys', () => {
  it('joins nested keys under the bundle name', () => {
    expect(flattenKeys({ list: { empty: 'x', title: 'y' } }, 'runs')).toEqual([
      'runs.list.empty',
      'runs.list.title',
    ])
  })
})

describe('findKeyProblems', () => {
  it('finds nothing when every language has the same keys', () => {
    expect(
      findKeyProblems({
        en: { runs: { list: { empty: 'No runs' } } },
        ko: { runs: { list: { empty: '(ko) No runs' } } },
      }),
    ).toEqual([])
  })

  it('reports a key that only English has as missing', () => {
    expect(
      findKeyProblems({
        en: { runs: { list: { empty: 'No runs', title: 'Runs' } } },
        ko: { runs: { list: { empty: '(ko) No runs' } } },
      }),
    ).toEqual(['ko: missing runs.list.title'])
  })

  it('reports a key that English lacks as extra', () => {
    expect(
      findKeyProblems({
        en: { runs: { list: { empty: 'No runs' } } },
        ko: { runs: { list: { empty: '(ko) No runs', title: '(ko) Runs' } } },
      }),
    ).toEqual(['ko: extra runs.list.title (not in en)'])
  })

  it('reports every key of a bundle file the other language does not have', () => {
    expect(
      findKeyProblems({
        en: { runs: { list: { empty: 'No runs' } }, common: { ok: 'OK' } },
        ko: { runs: { list: { empty: '(ko) No runs' } } },
      }),
    ).toEqual(['ko: missing common.ok'])
  })

  it('reports a language the app offers but has no folder for', () => {
    expect(findKeyProblems({ en: { common: { ok: 'OK' } } })).toEqual(['ko: no locale folder'])
  })

  it('needs English to compare against', () => {
    expect(findKeyProblems({ ko: { common: { ok: '(ko) OK' } } })).toEqual(['en: no locale folder'])
  })

  it('reports a folder for a language the app does not offer', () => {
    expect(
      findKeyProblems({
        en: { common: { ok: 'OK' } },
        ko: { common: { ok: '(ko) OK' } },
        fr: { common: { ok: '(fr) OK' } },
      }),
    ).toEqual(['fr: not a language the app offers'])
  })
})

describe('src/locales', () => {
  it('checks the languages the app offers', () => {
    expect(LANGUAGES).toEqual(APP_LANGUAGES)
  })

  it('has the same keys in every language', () => {
    expect(findKeyProblems(readLocales(DEFAULT_DIR))).toEqual([])
  })
})
