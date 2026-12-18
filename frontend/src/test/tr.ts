import i18n from '@/i18n'

const TAG = /<\/?[\w-]+\s*\/?>/g
// A number unlikely in a locale text; 7919000 + n stands for the n-th RegExp value of trPattern.
const PLACEHOLDER = 7919000
const PLACEHOLDER_INDEX = /7919(\d{3})/g

/**
 * The text a locale key shows in the language the test renders, with `options` filled in. Tests
 * find elements through it, so rewording a locale file does not break them. Tests that check the
 * words of a language switch keep their literal text so a missing translation still fails.
 */
export function tr(key: string, options?: Record<string, unknown>): string {
  return i18n.t(key, options ?? {})
}

/** `tr` without the tags of a <Trans> text, as an element's whole text content reads. */
export function trText(key: string, options?: Record<string, unknown>): string {
  return tr(key, options).replace(TAG, '')
}

/**
 * `tr` as a pattern that finds the text inside a longer one. A value given as a RegExp stands for
 * any text it matches, such as `{ count: /\d+/ }`. A text with tags for <Trans> keeps only what
 * comes before the first tag, since the tagged part renders in its own element.
 */
export function trPattern(key: string, options: Record<string, unknown> = {}): RegExp {
  // A RegExp value goes in as a number, so a plural `count` still picks its form, and is put back
  // as a pattern after escaping.
  const patterns: string[] = []
  const values = Object.fromEntries(
    Object.entries(options).map(([name, value]) =>
      value instanceof RegExp
        ? [name, PLACEHOLDER + patterns.push(value.source) - 1]
        : [name, value],
    ),
  )
  const text = tr(key, values).split(TAG)[0].trim()
  const escaped = text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(
    escaped.replace(PLACEHOLDER_INDEX, (_, index: string) => patterns[Number(index)]),
  )
}
