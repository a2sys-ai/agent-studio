import { useState } from 'react'

import { useRuns, useUpdateVariantTags } from '@/api/queries/runs'
import { Button } from '@/components/ui/button'
import { TagsInput } from '@/routes/experiments/TagsInput'
import { MAX_TAGS, tagCountsOf, tagTooLong } from '@/routes/runs/format'

/**
 * Tag editor in the Run header, applying one list to every repeat.
 * It holds the list while editing, since running repeats refetch and would reset chips being typed.
 */
export function RunTagsEditor({
  variantId,
  tags: initial,
  onClose,
}: {
  variantId: string
  tags: string[]
  onClose: () => void
}) {
  const [tags, setTags] = useState(initial)
  const [typed, setTyped] = useState('')
  // Same suggestions as the experiment screen, most used recently first.
  const { data: history } = useRuns()
  const update = useUpdateVariantTags()

  const save = () => update.mutate({ variantId, arg: tags }, { onSuccess: onClose })

  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <label htmlFor="run-tags" className="sr-only">
        Tags
      </label>
      <span className="min-w-[220px]">
        <TagsInput
          id="run-tags"
          value={tags}
          onChange={setTags}
          typed={typed}
          onTypedChange={setTyped}
          suggestions={tagCountsOf(history ?? [])}
        />
      </span>
      <span className="font-mono text-xs text-muted-foreground">
        {tags.length}/{MAX_TAGS}
      </span>
      <Button variant="outline" size="xs" onClick={onClose}>
        Cancel
      </Button>
      {/* Block saving with leftover text, which the user would think was added as a tag. */}
      <Button size="xs" disabled={update.isPending || tagTooLong(typed)} onClick={save}>
        Save
      </Button>
      {update.error && <span className="text-xs text-destructive">{update.error.message}</span>}
    </span>
  )
}
