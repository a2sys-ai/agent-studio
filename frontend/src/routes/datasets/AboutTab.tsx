import { useTranslation } from 'react-i18next'

import type { Dataset, DatasetStats, DatasetTask, TaskStats } from '@/api/queries/catalog'
import type { RunSummary } from '@/api/queries/runs'
import { useTaskDefinition } from '@/api/queries/tasks'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { pct } from '@/routes/experiments/stats'
import {
  SOURCE_LABEL,
  bestLineOf,
  categoryCounts,
  datasetNetworkText,
  descriptionOf,
  difficultyCounts,
  rateOf,
  sampleTasks,
  unfetchedText,
} from '@/routes/datasets/format'
import { DifficultyBar, DifficultyPill, Fact, Facts } from '@/routes/datasets/parts'

export function AboutTab({
  dataset,
  tasks,
  tasksFailed,
  stats,
  statsFailed,
  statsByTask,
  runs,
  onOpenTask,
}: {
  dataset: Dataset
  /** undefined means it was not received. */
  tasks: DatasetTask[] | undefined
  tasksFailed: boolean
  /** undefined means it was not received. null is a response with no stats. */
  stats: DatasetStats | null | undefined
  statsFailed: boolean
  statsByTask: Map<string, TaskStats>
  runs: RunSummary[] | undefined
  onOpenTask: (name: string, order: string[]) => void
}) {
  const { t } = useTranslation()
  const list = tasks ?? []
  const counts = difficultyCounts(list)
  const hasCounts = counts.easy + counts.medium + counts.hard > 0
  const categories = categoryCounts(list)
  const max = Math.max(1, ...categories.map(([, n]) => n))
  const best = bestLineOf(stats, dataset, runs)
  const samples = sampleTasks(list)
  const avgSeconds = stats?.avg_seconds_per_task ?? null
  return (
    <>
      {dataset.recommended_use && (
        <div className="mb-3.5 rounded-lg border bg-card px-3.5 py-2.5 text-[13px] leading-relaxed">
          <b className="block text-[11.5px] font-semibold">{t('datasets.about.recommendedUse')}</b>
          {dataset.recommended_use}
        </div>
      )}
      <Facts>
        <Fact label="Tasks" value={dataset.task_count} sub={datasetNetworkText(tasks)} />
        <Fact
          label="Difficulty"
          value={
            <div className="mt-2">
              <DifficultyBar counts={counts} total={dataset.task_count} />
            </div>
          }
          sub={
            hasCounts
              ? `easy ${counts.easy} · medium ${counts.medium} · hard ${counts.hard}`
              : tasks
                ? t('datasets.about.noMetadata')
                : unfetchedText(tasksFailed)
          }
        />
        <Fact
          label="Best score"
          title={
            best?.title ??
            (stats === undefined ? unfetchedText(statsFailed) : t('datasets.about.noRuns'))
          }
          value={stats?.best ? pct(stats.best.score) : '—'}
          sub={
            best?.line ??
            (stats === undefined ? unfetchedText(statsFailed) : t('datasets.about.noRuns'))
          }
        />
        <Fact
          label="Avg cost / task"
          value={stats?.avg_cost_per_task != null ? `$${stats.avg_cost_per_task.toFixed(2)}` : '—'}
          sub={
            stats?.avg_cost_per_task != null
              ? t('datasets.about.costSub', {
                  trials: stats.cost_trials.toLocaleString(),
                  models: stats.cost_models,
                })
              : stats === undefined
                ? unfetchedText(statsFailed)
                : t('datasets.about.noRecord')
          }
        />
        <Fact
          label="Avg duration / task"
          value={avgSeconds !== null ? `${(avgSeconds / 60).toFixed(1)} min` : '—'}
          sub={
            avgSeconds !== null
              ? stats?.concurrency.length
                ? t('datasets.about.durationSubConcurrency', {
                    concurrency: stats.concurrency.join(', '),
                  })
                : t('datasets.about.durationSub')
              : stats === undefined
                ? unfetchedText(statsFailed)
                : t('datasets.about.noRecord')
          }
        />
      </Facts>

      <div className="grid grid-cols-[repeat(auto-fit,minmax(280px,1fr))] items-start gap-3">
        <section className="rounded-lg border bg-card p-4">
          <h2 className="mb-2 text-sm font-semibold">Description</h2>
          <p className="mb-2.5 text-[13px] leading-relaxed">{descriptionOf(dataset)}</p>
          <KeyValue>
            <KeyValueRow label="Source">{SOURCE_LABEL[dataset.source]}</KeyValueRow>
            <KeyValueRow label="Name">
              <span className="font-mono text-xs">{dataset.name}</span>
            </KeyValueRow>
            <KeyValueRow label="Version">
              <span className="font-mono text-xs break-all">{dataset.version}</span>
            </KeyValueRow>
            <KeyValueRow label="Network">{datasetNetworkText(tasks)}</KeyValueRow>
          </KeyValue>
        </section>
        <section className="rounded-lg border bg-card p-4">
          <div className="mb-2 flex items-baseline gap-2">
            <h2 className="text-sm font-semibold">Categories</h2>
            <span className="ml-auto text-xs text-muted-foreground">
              {t('datasets.about.categoriesHint')}
            </span>
          </div>
          {categories.length ? (
            <div className="grid gap-1.5">
              {categories.map(([name, n]) => (
                <div
                  key={name}
                  className="grid grid-cols-[minmax(0,140px)_1fr_auto] items-center gap-2.5 text-[13px]"
                >
                  <span className="truncate">{name}</span>
                  <span className="relative h-1.5 rounded-full bg-muted">
                    <i
                      className="absolute inset-y-0 left-0 rounded-full bg-chart-1"
                      style={{ width: `${(n / max) * 100}%` }}
                    />
                  </span>
                  <span className="font-mono text-xs tabular-nums">{n}</span>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">
              {tasks ? t('datasets.about.noCategory') : ''}
            </p>
          )}
        </section>
      </div>

      <h2 className="mt-5 mb-2.5 text-sm font-semibold">
        Sample tasks
        <small className="ml-2 font-normal text-muted-foreground">
          {hasCounts ? t('datasets.about.samplesByDifficulty') : t('datasets.about.samplesFirst')}
        </small>
      </h2>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-2.5">
        {samples.map((t) => {
          const rate = rateOf(statsByTask.get(t.name))
          return (
            <SampleCard
              key={t.name}
              dataset={dataset}
              task={t}
              rate={rate}
              onOpen={() =>
                onOpenTask(
                  t.name,
                  samples.map((s) => s.name),
                )
              }
            />
          )
        })}
      </div>
    </>
  )
}

function SampleCard({
  dataset,
  task,
  rate,
  onOpen,
}: {
  dataset: Dataset
  task: DatasetTask
  rate: number | null
  onOpen: () => void
}) {
  return (
    <article
      role="button"
      tabIndex={0}
      data-task-row={task.name}
      onClick={onOpen}
      onKeyDown={(event) => event.key === 'Enter' && onOpen()}
      className="cursor-pointer rounded-lg border bg-card px-3 py-2.5 text-[12.5px] outline-none hover:border-primary-line focus-visible:ring-3 focus-visible:ring-ring/50"
    >
      <div className="flex items-center gap-1.5 font-mono font-semibold">
        <span className="truncate">{task.name}</span>
        {task.difficulty && <DifficultyPill value={task.difficulty} />}
        {rate !== null && (
          <span className="ml-auto font-mono text-xs font-normal whitespace-nowrap text-muted-foreground">
            Resolved {pct(rate)}
          </span>
        )}
      </div>
      <SampleInstruction dataset={dataset} task={task} />
    </article>
  )
}

/**
 * The instruction lives in the task definition; only
 * three cards need it, so each card fetches its own.
 */
function SampleInstruction({ dataset, task }: { dataset: Dataset; task: DatasetTask }) {
  const { data } = useTaskDefinition(dataset.name, dataset.version, task.name)
  return (
    <p className="mt-1 line-clamp-3 leading-normal text-muted-foreground">
      {data?.instruction ?? ''}
    </p>
  )
}
