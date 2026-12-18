import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { DialogBody } from '@/routes/experiments/DialogBody'
import { DiscardFooter } from '@/routes/experiments/DiscardFooter'
import { RepeatPill } from '@/routes/experiments/ExperimentBars'
import { useDiscardGuard } from '@/routes/experiments/useDiscardGuard'
import { SUB } from '@/routes/experiments/compare/labels'
import { isCounted, isLive, pct, startedOf, type Variant } from '@/routes/experiments/stats'
import { scoreRatioOf } from '@/routes/runs/format'
import { formatScore, isAccuracy } from '@/routes/runs/scoring'

/** Leaves repeats of a Run out or brings them back; one left makes a 1:1 compare. */
export function EditRunsDialog({
  name,
  variant,
  excluded: initial,
  onSave,
  onClose,
}: {
  name: string
  variant: Variant
  excluded: string[]
  onSave: (excluded: string[]) => void
  onClose: () => void
}) {
  const [excluded, setExcluded] = useState(initial)
  const { t } = useTranslation()
  const search = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState('')
  const [onlyPicked, setOnlyPicked] = useState(false)
  const repeats = variant.repeats.map((run, index) => ({ run, n: index + 1 }))
  const total = repeats.length
  const chosen = repeats.filter(({ run }) => !excluded.includes(run.id)).length
  const counted = repeats.filter(({ run }) => isCounted(run) && !excluded.includes(run.id)).length
  const needle = query.trim().toLowerCase()
  const shown = repeats.filter(
    ({ run, n }) =>
      (!needle || `#${n} ${run.run_id}`.toLowerCase().includes(needle)) &&
      (!onlyPicked || !excluded.includes(run.id)),
  )
  const dirty = excluded.length !== initial.length || excluded.some((id) => !initial.includes(id))
  const guard = useDiscardGuard(dirty, onClose)
  const set = (id: string, on: boolean) =>
    setExcluded((now) => (on ? now.filter((x) => x !== id) : [...new Set([...now, id])]))

  return (
    <Dialog open onOpenChange={(open) => !open && guard.requestClose()}>
      <DialogContent
        className="flex max-h-[calc(100dvh-2rem)] flex-col gap-4 p-5"
        // Focus the search field rather than the first button.
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          search.current?.focus()
        }}
      >
        <DialogHeader>
          <DialogTitle>Edit runs · {name}</DialogTitle>
          <DialogDescription>
            {t('experiments.editRuns.description', { chosen, count: total })}
          </DialogDescription>
        </DialogHeader>
        <DialogBody onSubmit={(event) => event.preventDefault()}>
          <div>
            <div className="mb-2 flex flex-wrap items-center gap-1.5">
              <Button variant="ghost" size="xs" onClick={() => setExcluded([])}>
                Select whole run
              </Button>
              <Button
                variant="ghost"
                size="xs"
                onClick={() => setExcluded(variant.repeats.filter(isCounted).map((run) => run.id))}
              >
                Clear whole run
              </Button>
              <span className="flex-1" />
              <Input
                ref={search}
                aria-label={t('experiments.editRuns.searchLabel')}
                placeholder={t('experiments.editRuns.searchPlaceholder')}
                className="h-7 w-[150px]"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              <Field orientation="horizontal" className="w-auto">
                <Switch id="er-only" checked={onlyPicked} onCheckedChange={setOnlyPicked} />
                <FieldLabel htmlFor="er-only">{t('experiments.editRuns.onlyPicked')}</FieldLabel>
              </Field>
            </div>
            <div className="divide-y overflow-hidden rounded-md border">
              {shown.map(({ run, n }) => {
                const done = run.status === 'completed'
                const counted = isCounted(run)
                const id = `er-${run.id}`
                return (
                  <div key={run.id} className="flex items-center gap-2 px-3 py-2">
                    <Checkbox
                      id={id}
                      checked={!excluded.includes(run.id)}
                      disabled={!counted}
                      onCheckedChange={(on) => set(run.id, on === true)}
                    />
                    <label htmlFor={id} className="min-w-0 flex-1 text-[13px]">
                      <b>#{n}</b> <time className={SUB}>{startedOf(run)}</time>
                      {counted && !done && (
                        <span className={SUB}>
                          {' · '}
                          {t('experiments.editRuns.ungradedLeftOut', {
                            count: run.ungraded_trials,
                          })}
                        </span>
                      )}
                      {!counted && (
                        <span className={SUB}>
                          {' · '}
                          {isLive(run)
                            ? t('experiments.editRuns.refreshWhenDone')
                            : t('experiments.editRuns.notCounted')}
                        </span>
                      )}
                    </label>
                    <span className="font-mono text-xs text-muted-foreground">
                      {done ? (
                        isAccuracy(run.scoring) ? (
                          pct(scoreRatioOf(run))
                        ) : (
                          formatScore(run.scoring, scoreRatioOf(run))
                        )
                      ) : (
                        <RepeatPill status={run.status} />
                      )}
                    </span>
                  </div>
                )
              })}
            </div>
          </div>
        </DialogBody>
        {guard.asking ? (
          <DiscardFooter onKeep={guard.keepEditing} onDiscard={onClose} />
        ) : (
          <DialogFooter>
            <Button variant="secondary" onClick={guard.requestClose}>
              Cancel
            </Button>
            <Button
              disabled={counted === 0}
              onClick={() => {
                onSave(excluded.filter((id) => variant.repeats.some((run) => run.id === id)))
                onClose()
              }}
            >
              Save
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  )
}
