import { useState } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'
import { UserName } from '@/components/UserName'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { SearchInput } from '@/components/ui/search-input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Tag } from '@/components/ui/tag'
import { DialogBody } from '@/routes/experiments/DialogBody'
import { DiscardFooter } from '@/routes/experiments/DiscardFooter'
import { RepeatPill } from '@/routes/experiments/ExperimentBars'
import { useDiscardGuard } from '@/routes/experiments/useDiscardGuard'
import { SUB } from '@/routes/experiments/compare/labels'
import {
  completedOf,
  pct,
  shortTasksetLabel,
  startedOf,
  variantLabelOf,
  variantMeanOf,
  variantStatusOf,
  type Variant,
} from '@/routes/experiments/stats'
import { formatScore, isAccuracy } from '@/routes/runs/scoring'

/** Radix Select does not accept an empty string as a value. */
const ALL = '__all__'

/**
 * Brings in Runs of the same taskset from other Experiments without copying them. `room` is the
 * slots left after this Experiment's checked Runs.
 */
export function AddGroupDialog({
  tasksetName,
  candidates,
  experimentNames,
  imported,
  room,
  onSave,
  onClose,
}: {
  tasksetName: string
  candidates: Variant[]
  experimentNames: Map<string, string>
  imported: string[]
  room: number
  onSave: (imported: string[]) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [picked, setPicked] = useState(imported)
  const [query, setQuery] = useState('')
  const [experiment, setExperiment] = useState('')
  const [tag, setTag] = useState(ALL)
  const experimentOf = (variant: Variant) => variant.repeats[0].experiment_id
  const nameOf = (variant: Variant) => experimentNames.get(experimentOf(variant)) ?? 'Experiment'
  const tagsOf = (variant: Variant) => [...new Set(variant.repeats.flatMap((run) => run.tags))]
  const experiments = [...new Set(candidates.map(experimentOf))]
  const tags = [...new Set(candidates.flatMap(tagsOf))].sort()
  const needle = query.trim().toLowerCase()
  const hits = candidates
    .filter((variant) => !experiment || experimentOf(variant) === experiment)
    .filter((variant) => tag === ALL || tagsOf(variant).includes(tag))
    .filter(
      (variant) =>
        !needle ||
        `${variantLabelOf(variant.repeats[0])} ${variant.repeats[0].run_by ?? ''} ${nameOf(variant)}`
          .toLowerCase()
          .includes(needle),
    )
  const full = picked.length >= room
  const same = picked.length === imported.length && picked.every((id) => imported.includes(id))
  const guard = useDiscardGuard(!same, onClose)
  const toggle = (id: string) =>
    setPicked((now) => (now.includes(id) ? now.filter((x) => x !== id) : [...now, id]))

  return (
    <Dialog open onOpenChange={(open) => !open && guard.requestClose()}>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] w-[min(40rem,calc(100vw-2rem))] flex-col gap-4 p-5">
        <DialogHeader>
          <DialogTitle>Add group</DialogTitle>
          <DialogDescription>
            <Trans
              i18nKey="experiments.addGroup.description"
              components={{
                taskset: (
                  <b className="break-all text-foreground">{shortTasksetLabel(tasksetName)}</b>
                ),
              }}
            />
          </DialogDescription>
        </DialogHeader>
        <DialogBody onSubmit={(event) => event.preventDefault()}>
          <div>
            <div className="mb-2.5 flex flex-wrap items-center gap-2">
              <Segmented
                aria-label="Experiment"
                value={experiment || ALL}
                onValueChange={(v) => setExperiment(v === ALL ? '' : v)}
              >
                <SegmentedItem value={ALL}>All</SegmentedItem>
                {experiments.map((id) => (
                  <SegmentedItem key={id} value={id}>
                    {experimentNames.get(id) ?? 'Experiment'}
                  </SegmentedItem>
                ))}
              </Segmented>
              <span className="w-36">
                <Select value={tag} onValueChange={setTag}>
                  <SelectTrigger aria-label="Tags">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={ALL}>All tags</SelectItem>
                    {tags.map((t) => (
                      <SelectItem key={t} value={t}>
                        {t}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </span>
              <span className="min-w-[180px] flex-1">
                <SearchInput
                  className="w-full"
                  aria-label={t('experiments.addGroup.searchLabel')}
                  placeholder="Search runs"
                  title={t('experiments.addGroup.searchTip')}
                  autoComplete="off"
                  spellCheck={false}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </span>
            </div>
            {hits.length ? (
              <div className="divide-y rounded-md border">
                {hits.map((variant) => {
                  const on = picked.includes(variant.id)
                  const id = `im-${variant.id}`
                  const first = variant.repeats[0]
                  const mean = variantMeanOf(variant)
                  return (
                    <div key={variant.id} className="flex items-center gap-2 px-3 py-2">
                      <Checkbox
                        id={id}
                        checked={on}
                        disabled={full && !on}
                        onCheckedChange={() => toggle(variant.id)}
                      />
                      <label htmlFor={id} className="min-w-0 flex-1 text-[13px]">
                        <span className="inline-flex flex-wrap items-center gap-1">
                          <Tag>{nameOf(variant)}</Tag> <b>{variantLabelOf(first)}</b>{' '}
                          <span className={SUB}>
                            {first.run_by && <UserName email={first.run_by} short />}
                          </span>
                          {tagsOf(variant).map((t) => (
                            <Tag key={t}>{t}</Tag>
                          ))}
                        </span>
                        <span className={`${SUB} block`}>
                          <Trans
                            i18nKey="experiments.addGroup.started"
                            components={{ time: <time>{startedOf(first)}</time> }}
                          />
                          {!callsRecordedOf(variant) && t('experiments.addGroup.callsNotRecorded')}
                        </span>
                      </label>
                      <span className="font-mono text-xs text-muted-foreground">
                        {variant.repeats.length} repeats ·{' '}
                        {completedOf(variant).length && mean !== null ? (
                          isAccuracy(first.scoring) ? (
                            pct(mean)
                          ) : (
                            formatScore(first.scoring, mean)
                          )
                        ) : (
                          <RepeatPill status={variantStatusOf(variant)} />
                        )}
                      </span>
                    </div>
                  )
                })}
              </div>
            ) : (
              <p className={SUB}>
                {candidates.length
                  ? t('experiments.addGroup.noMatch')
                  : t('experiments.addGroup.noCandidates')}
              </p>
            )}
          </div>
        </DialogBody>
        {guard.asking ? (
          <DiscardFooter onKeep={guard.keepEditing} onDiscard={onClose} />
        ) : (
          <DialogFooter>
            <span className={`${SUB} mr-auto self-center`}>
              {t('experiments.addGroup.footer', {
                picked: picked.length,
                count: Math.max(0, room - picked.length),
              })}
            </span>
            <Button variant="secondary" onClick={guard.requestClose}>
              Cancel
            </Button>
            <Button
              disabled={same}
              onClick={() => {
                onSave(picked)
                onClose()
              }}
            >
              {imported.length ? 'Update groups' : 'Add to comparison'}
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  )
}

/**
 * Same rule as Not recorded in the Summary. Without finished repeats it is still unknown, so it is
 * not reported as missing.
 */
function callsRecordedOf(variant: Variant) {
  const done = completedOf(variant)
  return done.length === 0 || done.some((run) => run.llm_calls_recorded)
}
