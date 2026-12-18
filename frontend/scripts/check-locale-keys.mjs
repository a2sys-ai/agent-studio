// Fails when a language the app offers has no folder under src/locales, or lacks a key that
// English has, or has one English lacks.
// Usage: node scripts/check-locale-keys.mjs [locales dir]
import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const SOURCE_LANGUAGE = 'en'

export const DEFAULT_DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), '../src/locales')

function isObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** `{ list: { empty: 'x' } }` under prefix `runs` gives `['runs.list.empty']`. */
export function flattenKeys(value, prefix) {
  if (!isObject(value)) return [prefix]
  return Object.entries(value).flatMap(([key, child]) => flattenKeys(child, `${prefix}.${key}`))
}

/** The languages the app offers, the same as `LANGUAGES` in `src/i18n/index.ts`. */
export const LANGUAGES = ['en', 'ko']

/**
 * @param {Record<string, Record<string, unknown>>} locales language -> bundle name -> parsed JSON
 * @param {string[]} languages the languages that must each have a folder
 * @returns {string[]} one line per missing folder or missing or extra key; empty when all match
 */
export function findKeyProblems(locales, languages = LANGUAGES) {
  const problems = []
  for (const language of Object.keys(locales).sort()) {
    if (!languages.includes(language)) problems.push(`${language}: not a language the app offers`)
  }
  for (const language of languages) {
    if (!locales[language]) problems.push(`${language}: no locale folder`)
  }
  if (!locales[SOURCE_LANGUAGE]) return problems

  const keysOf = (language) =>
    new Set(
      Object.entries(locales[language]).flatMap(([bundle, json]) => flattenKeys(json, bundle)),
    )
  const source = keysOf(SOURCE_LANGUAGE)
  for (const language of languages) {
    if (language === SOURCE_LANGUAGE || !locales[language]) continue
    const keys = keysOf(language)
    for (const key of source) {
      if (!keys.has(key)) problems.push(`${language}: missing ${key}`)
    }
    for (const key of keys) {
      if (!source.has(key)) problems.push(`${language}: extra ${key} (not in ${SOURCE_LANGUAGE})`)
    }
  }
  return problems
}

/** Reads `<dir>/<language>/<bundle>.json` into language -> bundle name -> parsed JSON. */
export function readLocales(dir) {
  const locales = {}
  for (const language of readdirSync(dir, { withFileTypes: true })) {
    if (!language.isDirectory()) continue
    locales[language.name] = {}
    for (const file of readdirSync(path.join(dir, language.name))) {
      if (!file.endsWith('.json')) continue
      const filePath = path.join(dir, language.name, file)
      try {
        locales[language.name][file.slice(0, -'.json'.length)] = JSON.parse(
          readFileSync(filePath, 'utf8'),
        )
      } catch (error) {
        throw new Error(`${filePath}: ${error.message}`, { cause: error })
      }
    }
  }
  return locales
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const dir = path.resolve(process.argv[2] ?? DEFAULT_DIR)
  const problems = findKeyProblems(readLocales(dir))
  if (problems.length > 0) {
    console.error(`Locale files under ${dir} do not have the same keys:`)
    for (const problem of problems) console.error(`  ${problem}`)
    process.exit(1)
  }
  console.log(`Locale keys match across languages in ${dir}.`)
}
