import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  useAllDatasets,
  useDatasets,
  useDatasetBests,
  useDatasetTaskSummaries,
  useSetDatasetPublished,
  type Dataset,
  type BestRun,
  type DatasetTaskSummary,
} from '@/api/queries/catalog'
import { useRuns, type RunSummary } from '@/api/queries/runs'
import { useTaskSets, type TaskSetSummary } from '@/api/queries/taskSets'
import { PageHeader } from '@/components/PageHeader'
import { Tooltip } from '@/components/Tooltip'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import { SearchInput } from '@/components/ui/search-input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tag } from '@/components/ui/tag'
import { pct } from '@/routes/experiments/stats'
import {
  belongsTo,
  benchmarkRuns,
  descriptionOf,
  experimentsOf,
  titleOf,
  unfetchedText,
} from '@/routes/datasets/format'
import { publishFailure, setsFailedMessage } from '@/routes/datasets/messages'
import {
  CategoryTag,
  DifficultyBar,
  Flash,
  PublishSwitch,
  SourceBadge,
  VersionMeta,
} from '@/routes/datasets/parts'

type Scope = 'published' | 'all'

/** Public dataset cards for users; Published and All registry tables for admins. */
export function DatasetList({
  admin,
  onOpen,
}: {
  admin: boolean
  onOpen: (dataset: Dataset) => void
}) {
  const { t } = useTranslation()
  const published = useDatasets()
  const all = useAllDatasets(admin)
  const source = admin ? all : published
  const { data: sets, isError: setsFailed } = useTaskSets()
  const { data: runs } = useRuns()
  const publish = useSetDatasetPublished()
  const [scope, setScope] = useState<Scope>('published')
  const [query, setQuery] = useState('')
  const [flash, setFlash] = useState('')

  const everything = source.data ?? []
  const publishedList = admin ? everything.filter((d) => d.published) : everything
  const scoped = admin && scope === 'all' ? everything : publishedList
  const needle = query.trim().toLowerCase()
  const shown = scoped.filter(
    (d) =>
      !needle ||
      `${titleOf(d)} ${d.name} ${d.version} ${descriptionOf(d)}`.toLowerCase().includes(needle),
  )
  // The count is unknown before the dataset list arrives. Do not show 0.
  const known = source.data !== undefined
  const countOf = (n: number) => (known ? n : '–')

  const togglePublish = (d: Dataset, next: boolean) =>
    publish.mutate(
      { name: d.name, version: d.version, published: next },
      {
        onSuccess: () =>
          setFlash(
            next
              ? t('datasets.messages.datasetPublished', { name: titleOf(d) })
              : t('datasets.messages.datasetUnpublished', { name: titleOf(d) }),
          ),
        onError: (error) => setFlash(publishFailure(error)),
      },
    )

  return (
    <>
      <PageHeader
        title="Datasets"
        actions={
          <>
            {admin && (
              <Segmented
                aria-label="Scope"
                value={scope}
                onValueChange={(value) => setScope(value as Scope)}
              >
                <SegmentedItem value="published">
                  Published ({countOf(publishedList.length)})
                </SegmentedItem>
                <SegmentedItem value="all">
                  All registry ({countOf(everything.length)})
                </SegmentedItem>
              </Segmented>
            )}
            <SearchInput
              aria-label="Search datasets"
              placeholder="Search datasets"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onClear={() => setQuery('')}
              autoComplete="off"
              className="w-[220px]"
            />
            {needle && (
              <span className="text-xs text-muted-foreground">
                {countOf(shown.length)} / {countOf(scoped.length)}
              </span>
            )}
          </>
        }
      />
      <Flash message={flash} onDismiss={() => setFlash('')} />
      {setsFailed && (
        <Alert tone="warn" className="mb-3">
          <AlertDescription className="text-foreground">{setsFailedMessage()}</AlertDescription>
        </Alert>
      )}
      {source.isPending || source.isError ? (
        <Empty>
          <EmptyTitle className="font-normal text-muted-foreground">
            {source.isError ? t('datasets.messages.datasetsFailed') : t('datasets.list.loading')}
          </EmptyTitle>
        </Empty>
      ) : admin ? (
        <AdminTable
          datasets={shown}
          sets={sets}
          runs={runs}
          onOpen={onOpen}
          onPublish={togglePublish}
        />
      ) : (
        <Cards datasets={shown} sets={sets} runs={runs} onOpen={onOpen} />
      )}
    </>
  )
}

const runsOf = (runs: RunSummary[], d: Pick<Dataset, 'name' | 'version'>) =>
  benchmarkRuns(runs).filter((run) => run.benchmark === d.name && run.subset === d.version)

const setsOf = (sets: TaskSetSummary[], d: Pick<Dataset, 'name' | 'version'>) =>
  sets.filter((set) => belongsTo(set, d.name, d.version))

function AdminTable({
  datasets,
  sets,
  runs,
  onOpen,
  onPublish,
}: {
  datasets: Dataset[]
  /** undefined means it was not received. The count is shown as –. */
  sets: TaskSetSummary[] | undefined
  runs: RunSummary[] | undefined
  onOpen: (dataset: Dataset) => void
  onPublish: (dataset: Dataset, next: boolean) => void
}) {
  const { t } = useTranslation()
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Dataset</TableHead>
          <TableHead>Source</TableHead>
          <TableHead>Version</TableHead>
          <TableHead className="text-right">Tasks</TableHead>
          <TableHead>Status</TableHead>
          <TableHead className="text-right">Experiments</TableHead>
          <TableHead className="text-right">Runs</TableHead>
          <TableHead>Note</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {datasets.length === 0 ? (
          <TableRow>
            <TableCell colSpan={8} className="text-muted-foreground">
              {t('datasets.list.noMatch')}
            </TableCell>
          </TableRow>
        ) : (
          datasets.map((d) => (
            <TableRow
              key={`${d.name} ${d.version}`}
              className="cursor-pointer"
              onClick={() => onOpen(d)}
            >
              <TableCell>
                <b>{titleOf(d)}</b>{' '}
                <span className="font-mono text-xs text-muted-foreground">{d.name}</span>
              </TableCell>
              <TableCell>
                <SourceBadge source={d.source} />
              </TableCell>
              <TableCell>
                <VersionMeta version={d.version} />
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">{d.task_count}</TableCell>
              <TableCell>
                <PublishSwitch
                  on={d.published}
                  label={d.published ? 'Published' : 'Unpublished'}
                  title={
                    d.published
                      ? t('datasets.list.publishedSwitch')
                      : t('datasets.list.unpublishedSwitch')
                  }
                  onChange={(next) => onPublish(d, next)}
                />
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">
                {sets ? experimentsOf(setsOf(sets, d)).length : '–'}
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">
                {runs ? runsOf(runs, d).length : '–'}
              </TableCell>
              <TableCell className="text-xs text-muted-foreground">
                {!d.runnable && (
                  <Tooltip
                    label={
                      d.unrunnable_code
                        ? t(UNRUNNABLE_TEXT[d.unrunnable_code])
                        : (d.unrunnable_reason ?? '')
                    }
                  >
                    <Tag color="amber" tabIndex={0} className="mr-1.5 font-sans">
                      {t('datasets.list.notRunnable')}
                    </Tag>
                  </Tooltip>
                )}
                <PartlyRunnableTag dataset={d} />
                {d.note}
              </TableCell>
            </TableRow>
          ))
        )}
      </TableBody>
    </Table>
  )
}

/** Tag for a dataset where only some problems can run in this environment, with how many cannot. */
function PartlyRunnableTag({ dataset: d }: { dataset: Dataset }) {
  const { t } = useTranslation()
  if (!d.runnable || d.unrunnable_task_count === 0) return null
  return (
    <Tooltip label={t('datasets.list.partlyRunnableTip', { count: d.unrunnable_task_count })}>
      <Tag color="amber" tabIndex={0} className="mr-1.5 font-sans">
        {t('datasets.list.partlyRunnable')}
      </Tag>
    </Tooltip>
  )
}

/** Language file key per reason an entry cannot run. */
const UNRUNNABLE_TEXT: Record<NonNullable<Dataset['unrunnable_code']>, string> = {
  image_missing: 'datasets.list.unrunnableImageMissing',
}

function Cards({
  datasets,
  sets,
  runs,
  onOpen,
}: {
  datasets: Dataset[]
  /** undefined means it was not received. The count is shown as –. */
  sets: TaskSetSummary[] | undefined
  runs: RunSummary[] | undefined
  onOpen: (dataset: Dataset) => void
}) {
  const { t } = useTranslation()
  const bestsQuery = useDatasetBests()
  const summariesQuery = useDatasetTaskSummaries()
  const bests = bestsQuery.data
  const summaries = summariesQuery.data
  if (!datasets.length)
    return (
      <Empty>
        <EmptyTitle className="font-normal text-muted-foreground">
          {t('datasets.list.noMatch')}
        </EmptyTitle>
      </Empty>
    )
  return (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(300px,1fr))] gap-3">
      {datasets.map((d) => (
        <DatasetCard
          key={`${d.name} ${d.version}`}
          dataset={d}
          best={bests && (bests.get(`${d.name}\n${d.version}`) ?? null)}
          bestsFailed={bestsQuery.isError}
          summary={summaries && (summaries.get(`${d.name}\n${d.version}`) ?? null)}
          sets={sets && setsOf(sets, d)}
          runs={runs && runsOf(runs, d).length}
          onOpen={() => onOpen(d)}
        />
      ))}
    </div>
  )
}

function DatasetCard({
  dataset: d,
  best,
  bestsFailed,
  summary,
  sets,
  runs,
  onOpen,
}: {
  dataset: Dataset
  /** undefined means the best runs were not received; null means this dataset has none. */
  best: BestRun | null | undefined
  bestsFailed: boolean
  /** undefined means the task summaries were not received; the difficulty line stays hidden. */
  summary: DatasetTaskSummary | null | undefined
  /** undefined means it was not received. */
  sets: TaskSetSummary[] | undefined
  runs: number | undefined
  onOpen: () => void
}) {
  const { t } = useTranslation()
  const experiments = sets ? experimentsOf(sets).length : 0
  const counts = summary
    ? { easy: summary.easy, medium: summary.medium, hard: summary.hard }
    : { easy: 0, medium: 0, hard: 0 }
  const hasDifficulty = counts.easy + counts.medium + counts.hard > 0
  const bestTasks = best ? (best.task_count ?? best.done) : 0
  return (
    <article
      role="link"
      tabIndex={0}
      aria-label={titleOf(d)}
      onClick={onOpen}
      onKeyDown={(event) => event.key === 'Enter' && onOpen()}
      className="flex min-w-0 cursor-pointer flex-col rounded-lg border bg-card p-4 text-[13px] transition-colors outline-none hover:border-primary-line focus-visible:ring-3 focus-visible:ring-ring/50"
    >
      <div className="flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <h3 className="min-w-0 text-[15px] leading-snug font-semibold break-words">
            {titleOf(d)}
          </h3>
          <SourceBadge source={d.source} />
          <span className="ml-auto max-w-[14ch] min-w-0 shrink-0 truncate">
            <VersionMeta version={d.version} />
          </span>
        </div>
        {experiments > 0 && (
          <p className="mt-1.5 text-xs text-muted-foreground">
            {t('datasets.list.usedInExperiments', { count: experiments })}
          </p>
        )}
        {d.unrunnable_task_count > 0 && (
          <p className="mt-1.5 text-xs">
            <PartlyRunnableTag dataset={d} />
          </p>
        )}
        <p className="mt-1.5 line-clamp-2 leading-relaxed text-muted-foreground">
          {descriptionOf(d)}
        </p>
        {hasDifficulty && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <DifficultyBar counts={counts} total={d.task_count} width={90} />
            <span>
              easy {counts.easy} · medium {counts.medium} · hard {counts.hard}
            </span>
          </div>
        )}
        {summary && summary.categories.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1">
            {summary.categories.slice(0, 3).map(({ name, count }) => (
              <CategoryTag key={name} value={name} count={count} />
            ))}
          </div>
        )}
      </div>
      <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2.5 border-t pt-3">
        <div className="grid gap-0.5">
          <dt className="text-xs text-muted-foreground">Tasks</dt>
          <dd className="font-mono tabular-nums">{d.task_count}</dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="text-xs text-muted-foreground">Best score</dt>
          <dd
            className="font-mono tabular-nums"
            title={best === undefined ? unfetchedText(bestsFailed) : undefined}
          >
            {best ? pct(best.score) : best === undefined ? '–' : '—'}
            {best && (
              <small className="ml-1 text-xs text-muted-foreground">
                {bestTasks === d.task_count ? 'full' : `${bestTasks}/${d.task_count}`}
              </small>
            )}
          </dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="text-xs text-muted-foreground">Runs</dt>
          <dd className="font-mono tabular-nums">{runs ?? '–'}</dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="text-xs text-muted-foreground">Published tasksets</dt>
          <dd className="font-mono tabular-nums">
            {sets ? sets.filter((s) => s.published).length : '–'}
          </dd>
        </div>
      </dl>
    </article>
  )
}
