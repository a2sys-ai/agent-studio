import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import type { RunSummary } from '@/api/queries/runs'
import type { TaskSetSummary } from '@/api/queries/taskSets'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'
import { Button } from '@/components/ui/button'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { ExperimentFormDialog } from '@/routes/experiments/ExperimentFormDialog'
import { pct } from '@/routes/experiments/stats'
import { bestRunOf } from '@/routes/datasets/format'

/**
 * Use in New Experiment. With several public tasksets, pick one first.
 * Then create the experiment and open Add runs with that taskset selected.
 */
export function UseInNewExperiment({
  datasetTitle,
  sets,
  runs,
  taskSetId,
  onClose,
}: {
  datasetTitle: string
  /** Public tasksets of this dataset version. */
  sets: TaskSetSummary[]
  runs: RunSummary[]
  /** When opened from a taskset page, that taskset is used without asking. */
  taskSetId?: string
  onClose: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const direct = taskSetId ?? (sets.length === 1 ? sets[0].id : '')
  const [pick, setPick] = useState(sets[0]?.id ?? '')
  const [chosen, setChosen] = useState(direct)
  const chosenSet = sets.find((set) => set.id === chosen)

  if (chosen)
    return (
      <ExperimentFormDialog
        mode="new"
        taskSetName={chosenSet?.name}
        onClose={onClose}
        onCreated={(created) =>
          void navigate(`/experiments/${created.id}?add_runs=1&add_runs_taskset=${chosen}`)
        }
      />
    )

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="grid grid-cols-[minmax(0,1fr)] gap-4 p-5">
        <DialogHeader>
          <DialogTitle>{t('datasets.useInNewExperiment.title')}</DialogTitle>
          <DialogDescription>
            {t('datasets.useInNewExperiment.description', { dataset: datasetTitle })}
          </DialogDescription>
        </DialogHeader>
        <RadioGroup value={pick} onValueChange={setPick} className="gap-0">
          {sets.map((set) => {
            const best = bestRunOf(runs.filter((run) => run.task_set_id === set.id))
            return (
              <label
                key={set.id}
                className="flex min-w-0 cursor-pointer items-center gap-2 border-t py-2 text-[13px]"
              >
                <RadioGroupItem value={set.id} aria-label={set.name} />
                <b className="whitespace-nowrap">{set.name}</b>
                <span className="text-xs whitespace-nowrap text-muted-foreground">
                  {set.task_count} tasks · Runs {set.run_count}
                  {best && ` · Best ${pct(best.score)}`}
                </span>
                <span className="ml-auto min-w-0 truncate text-xs text-muted-foreground">
                  {set.description}
                </span>
              </label>
            )
          })}
        </RadioGroup>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button disabled={!pick} onClick={() => setChosen(pick)}>
            Open New Experiment
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
