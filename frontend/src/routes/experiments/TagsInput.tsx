import { useTranslation } from 'react-i18next'

import { Tag } from '@/components/ui/tag'
import { MAX_TAG_LENGTH, MAX_TAGS, normalizeTag, tagTooLong } from '@/routes/runs/format'

/** Suggestions shown at once; more would turn one form field into a list. */
const MAX_SUGGESTIONS = 8

/** Input that stacks tags as chips; Enter or comma adds, × or Backspace removes. */
export function TagsInput({
  id,
  value,
  onChange,
  typed,
  onTypedChange,
  suggestions,
}: {
  id: string
  value: string[]
  onChange: (tags: string[]) => void
  // Text being typed; the form checks for leftover text and blocks submission.
  typed: string
  onTypedChange: (typed: string) => void
  suggestions: { tag: string; count: number }[]
}) {
  const { t } = useTranslation()
  const full = value.length >= MAX_TAGS

  const add = (raw: string) => {
    // The server checks length after normalizing (normalize_tags), and lowercasing can lengthen
    // text. The typed text stays so the user can see what was rejected.
    if (tagTooLong(raw)) return
    const tag = normalizeTag(raw)
    onTypedChange('')
    if (tag === '' || full || value.includes(tag)) return
    onChange([...value, tag])
  }

  const remove = (tag: string) => onChange(value.filter((kept) => kept !== tag))

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    // Enter would submit the form; adding a tag must not start a run.
    if (event.key === 'Enter' || event.key === ',') {
      event.preventDefault()
      add(typed)
      return
    }
    if (event.key === 'Backspace' && typed === '' && value.length > 0) {
      remove(value[value.length - 1])
    }
  }

  const unused = suggestions
    .filter((suggestion) => !value.includes(suggestion.tag))
    .slice(0, MAX_SUGGESTIONS)

  return (
    <div>
      <div
        data-slot="chips-input"
        className="flex min-h-8 w-full min-w-0 cursor-text flex-wrap items-center gap-1 rounded-md border border-input bg-card px-1 py-1 text-[13px] transition-[border-color,box-shadow] focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50 hover:border-muted-foreground/40"
      >
        {value.map((tag) => (
          <Tag key={tag} onRemove={() => remove(tag)}>
            {tag}
          </Tag>
        ))}
        <input
          id={id}
          value={typed}
          onChange={(event) => onTypedChange(event.target.value)}
          onKeyDown={onKeyDown}
          // Losing half-typed text would make the user think the tag was added.
          onBlur={() => add(typed)}
          disabled={full}
          placeholder={value.length ? '' : 'baseline'}
          autoComplete="off"
          spellCheck={false}
          className="h-[22px] min-w-24 flex-1 bg-transparent px-1.5 text-[13px] text-foreground outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed"
        />
      </div>
      {tagTooLong(typed) && (
        <p className="mt-1 text-[11.5px] text-destructive">
          {t('common.tagsInput.tooLong', { max: MAX_TAG_LENGTH })}
        </p>
      )}

      {unused.length > 0 && !full && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
          <span className="text-[11.5px] text-subtle">{t('common.tagsInput.recent')}</span>
          {unused.map(({ tag, count }) => (
            <button
              key={tag}
              type="button"
              onClick={() => add(tag)}
              className="rounded-full border bg-card px-2 py-0.5 text-[11.5px] text-muted-foreground hover:border-primary hover:text-foreground"
            >
              {tag}
              <span className="ml-1 text-subtle tabular-nums">{count}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
