import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import type { Dataset, DatasetStats } from '@/api/queries/catalog'
import type { RunSummary } from '@/api/queries/runs'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { UserName } from '@/components/UserName'
import { Tag } from '@/components/ui/tag'
import { pct, stampOf, startOf } from '@/routes/experiments/stats'
import { scoreRatioOf } from '@/routes/runs/format'
import { pathOfRun } from '@/routes/runs/paths'
import {
  bestLineOf,
  runLabelOf,
  runNameOf,
  tasksetLabelOf,
  unfetchedText,
} from '@/routes/datasets/format'
import { ExperimentChips } from '@/routes/datasets/parts'

export function UsageTab({
  dataset,
  runs,
  runsFailed,
  stats,
  statsFailed,
  experiments,
  setsFailed,
}: {
  dataset: Dataset
  /** undefined means it was not received. */
  runs: RunSummary[] | undefined
  runsFailed: boolean
  /** undefined means it was not received. null is a response with no stats. */
  stats: DatasetStats | null | undefined
  statsFailed: boolean
  /** From the taskset list. undefined means it was not received. */
  experiments: { id: string; name: string }[] | undefined
  setsFailed: boolean
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const best = bestLineOf(stats, dataset, runs)
  const recent = [...(runs ?? [])].sort((a, b) => startOf(b).localeCompare(startOf(a)))
  return (
    <>
      <div className="mb-2.5 flex flex-wrap items-center gap-2 text-[13px]">
        <span>
          Experiments <b>{experiments ? experiments.length : '–'}</b>
        </span>
        <span className="text-muted-foreground">·</span>
        <span>
          Runs <b>{runs ? runs.length : '–'}</b>
        </span>
        <span className="text-muted-foreground">·</span>
        <span
          title={
            best?.title ??
            (stats === undefined ? unfetchedText(statsFailed) : t('datasets.usage.noRuns'))
          }
        >
          Best score <b>{stats?.best ? pct(stats.best.score) : '—'}</b>
        </span>
      </div>
      <h2 className="mb-2 text-[13px] font-semibold">
        {t('datasets.usage.recentRuns')}
        <small className="ml-2 font-normal text-muted-foreground">
          {t('datasets.usage.recentRunsHint')}
        </small>
      </h2>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Run</TableHead>
            <TableHead>Model</TableHead>
            <TableHead>Taskset</TableHead>
            <TableHead>Run by</TableHead>
            <TableHead className="text-right">Score</TableHead>
            <TableHead className="text-right">Cost</TableHead>
            <TableHead>Started</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {!runs ? (
            <TableRow>
              <TableCell colSpan={7} className="text-muted-foreground">
                {unfetchedText(runsFailed, 'runs')}
              </TableCell>
            </TableRow>
          ) : recent.length === 0 ? (
            <TableRow>
              <TableCell colSpan={7} className="text-muted-foreground">
                {t('datasets.usage.empty')}
              </TableCell>
            </TableRow>
          ) : (
            recent.map((run) => (
              <TableRow
                key={run.id}
                className="cursor-pointer"
                onClick={() => void navigate(pathOfRun(run))}
              >
                <TableCell className="max-w-[360px]" title={runLabelOf(run, runs)}>
                  <RunName run={run} runs={runs} />
                </TableCell>
                <TableCell>
                  <Tag>{run.model}</Tag>
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {tasksetLabelOf(run)}
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {run.run_by && <UserName email={run.run_by} short />}
                </TableCell>
                <TableCell className="text-right font-mono tabular-nums">
                  {run.done === 0 ? '–' : pct(scoreRatioOf(run))}
                </TableCell>
                <TableCell className="text-right font-mono tabular-nums">
                  ${run.cost_usd.toFixed(2)}
                </TableCell>
                <TableCell className="font-mono text-xs text-muted-foreground">
                  {stampOf(startOf(run))}
                </TableCell>
              </TableRow>
            ))
          )}
        </TableBody>
      </Table>
      <p className="mt-2 text-xs text-muted-foreground">{t('datasets.usage.footnote')}</p>
      <section className="mt-3 rounded-lg border bg-card p-4">
        <h2 className="mb-2 text-sm font-semibold">{t('datasets.usage.experiments')}</h2>
        {!experiments ? (
          <p className="text-xs text-muted-foreground">{unfetchedText(setsFailed, 'tasksets')}</p>
        ) : experiments.length ? (
          <ExperimentChips experiments={experiments} />
        ) : (
          <p className="text-xs text-muted-foreground">{t('datasets.usage.noExperiments')}</p>
        )}
        <p className="mt-2.5 text-xs text-muted-foreground">
          {t('datasets.usage.experimentsHint')}
        </p>
      </section>
    </>
  )
}

/** Long names are truncated, but the repeat number always shows. */
function RunName({ run, runs }: { run: RunSummary; runs: RunSummary[] }) {
  const { name, repeat } = runNameOf(run, runs)
  return (
    <b className="flex min-w-0 gap-1 whitespace-nowrap">
      <span className="truncate">{name}</span>
      {repeat > 0 && <span className="shrink-0">#{repeat}</span>}
    </b>
  )
}
