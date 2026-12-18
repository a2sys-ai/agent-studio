import { Check, Trash2, TriangleAlert } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import { ApiError } from '@/api/client'
import { useSharedAgents } from '@/api/queries/agents'
import { useCompareReports } from '@/api/queries/compareReports'
import { useDeleteExperiment, type Experiment } from '@/api/queries/experiments'
import { useRuns } from '@/api/queries/runs'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogImpact,
  DialogImpactRow,
  DialogTitle,
} from '@/components/Dialog'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { UNFINISHED_RUNS } from '@/routes/experiments/messages'
import { benchmarkRunsOf, isLive, variantsOf } from '@/routes/experiments/stats'

/**
 * Delete the experiment with its Runs, agent links and reports; refused while a run is unfinished.
 * Agents linked only to this experiment are deleted too.
 */
export function DeleteExperimentDialog({
  experiment,
  onClose,
}: {
  experiment: Experiment
  onClose: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const remove = useDeleteExperiment()
  const { data: runs, error: runsError } = useRuns()
  const { data: shared, error: sharedError } = useSharedAgents()
  const { data: reports, error: reportsError } = useCompareReports(experiment.id)

  const mine = (runs ?? []).filter((run) => run.experiment_id === experiment.id)
  const repeats = benchmarkRunsOf(mine, experiment.id)
  const forks = mine.length - repeats.length
  const live = mine.some(isLive)
  const linked = (shared ?? []).filter((agent) =>
    agent.links.some((link) => link.experiment_id === experiment.id),
  )
  const gone = linked.filter((agent) => agent.links.length === 1).length
  const kept = linked.length - gone
  // A list that failed to load is not zero items; say it is
  // loading or failed instead of a count, and block deletion.
  const lists = [
    { name: 'Run', data: runs, error: runsError },
    { name: 'agent', data: shared, error: sharedError },
    { name: t('experiments.deleteDialog.reports'), data: reports, error: reportsError },
  ]
  const failed = lists.filter((list) => list.error)
  const waiting = lists.filter((list) => list.data === undefined && !list.error)
  const counts = [
    runs &&
      t('experiments.deleteDialog.runCounts', {
        runs: t('experiments.deleteDialog.runCount', { count: variantsOf(repeats).length }),
        repeats: t('experiments.deleteDialog.repeatCount', { count: repeats.length }),
        forks: t('experiments.deleteDialog.forkCount', { count: forks }),
      }),
    shared &&
      t('experiments.deleteDialog.agentCounts', {
        links: t('experiments.deleteDialog.linkCount', { count: linked.length }),
        unused: t('experiments.deleteDialog.unusedAgentCount', { count: gone }),
      }),
    reports && t('experiments.deleteDialog.reportCount', { count: reports.length }),
  ].filter(Boolean)
  const refused = remove.error instanceof ApiError && remove.error.status === 409

  const close = () => {
    if (remove.isPending) return
    onClose()
  }

  return (
    <Dialog open onOpenChange={(next) => !next && close()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle className="inline-flex items-center gap-2">
            <TriangleAlert aria-hidden className="size-4 text-crit" />
            {t('experiments.deleteDialog.title')}
          </DialogTitle>
          <DialogDescription>
            <b className="font-semibold text-foreground">{experiment.name}</b>.{' '}
            {t('experiments.deleteDialog.cannotUndo')}
          </DialogDescription>
        </DialogHeader>
        {(live || refused) && (
          <Alert tone="crit">
            <AlertDescription>{UNFINISHED_RUNS}</AlertDescription>
          </Alert>
        )}
        {failed.map(({ name, error }) => (
          <Alert key={name} tone="crit">
            <AlertDescription>
              {t('experiments.deleteDialog.listFailed', { name, message: error!.message })}
            </AlertDescription>
          </Alert>
        ))}
        <DialogImpact className="border">
          <DialogImpactRow
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Trash2 aria-hidden className="size-3.5 text-crit" />
                <b className="font-semibold text-crit">{t('experiments.deleteDialog.goneLabel')}</b>
              </span>
            }
          >
            {counts.join(', ')}
            {waiting.length > 0 && (
              <span className="text-muted-foreground">
                {counts.length > 0 && '. '}
                {t('experiments.deleteDialog.listLoading', {
                  names: waiting.map(({ name }) => name).join(', '),
                })}
              </span>
            )}
          </DialogImpactRow>
          <DialogImpactRow
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Check aria-hidden className="size-3.5 text-good" />
                <b className="font-semibold text-good">{t('experiments.deleteDialog.keptLabel')}</b>
              </span>
            }
          >
            {kept > 0 && t('experiments.deleteDialog.keptAgents', { count: kept })}
            {t('experiments.deleteDialog.keptOutputs')}
          </DialogImpactRow>
        </DialogImpact>
        {remove.error && !refused && (
          <p role="alert" className="text-xs text-crit">
            {remove.error.message}
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" disabled={remove.isPending} onClick={close}>
            Cancel
          </Button>
          <Button
            variant="danger"
            disabled={live || remove.isPending || lists.some((list) => list.data === undefined)}
            onClick={() =>
              remove.mutate(experiment.id, { onSuccess: () => void navigate('/experiments') })
            }
          >
            Delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
