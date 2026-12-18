import i18n, { type Resource } from 'i18next'
import { initReactI18next } from 'react-i18next'

import { DEFAULT_LANGUAGE } from './defaultLanguage'

export const LANGUAGES = ['en', 'ko'] as const
export type Language = (typeof LANGUAGES)[number]

const STORAGE_KEY = 'studio-language'

/**
 * Each `locales/<language>/<bundle>.json` is mounted under its bundle name, so a key reads
 * `<bundle>.<screen>.<element>` and a new bundle needs no change here.
 */
function loadResources(): Resource {
  const files = import.meta.glob<Record<string, unknown>>('../locales/*/*.json', {
    eager: true,
    import: 'default',
  })
  const resources: Resource = {}
  for (const [path, bundle] of Object.entries(files)) {
    const [, language, name] = path.match(/locales\/([^/]+)\/([^/]+)\.json$/)!
    resources[language] ??= { translation: {} }
    Object.assign(resources[language].translation, { [name]: bundle })
  }
  return resources
}

function isLanguage(value: unknown): value is Language {
  return LANGUAGES.includes(value as Language)
}

/** The app must load even in browsers that block storage; remembering the language matters less. */
export function initialLanguage(): Language {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    return isLanguage(stored) ? stored : DEFAULT_LANGUAGE
  } catch {
    return DEFAULT_LANGUAGE
  }
}

/** Each language is named in itself, so people can find theirs whatever is showing now. */
export function nativeName(language: Language) {
  return new Intl.DisplayNames([language], { type: 'language' }).of(language) ?? language
}

export function setLanguage(language: Language) {
  try {
    localStorage.setItem(STORAGE_KEY, language)
  } catch {
    // Ignore; the next visit starts in the default language again.
  }
  void i18n.changeLanguage(language)
}

i18n.on('languageChanged', (language) => {
  document.documentElement.lang = language
})

void i18n.use(initReactI18next).init({
  resources: loadResources(),
  lng: initialLanguage(),
  // English is the source language, so a key missing elsewhere still shows readable text.
  fallbackLng: 'en',
  supportedLngs: LANGUAGES,
  // React already escapes rendered text.
  interpolation: { escapeValue: false },
  initAsync: false,
})

export default i18n
