import { ArrowDown, ArrowUp, Info, Plus } from 'lucide-react'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import { useMe } from '@/api/queries/auth'
import { useExperiments } from '@/api/queries/experiments'
import { useRuns } from '@/api/queries/runs'
import { useTaskSetNames } from '@/api/queries/taskSets'
import { Tooltip } from '@/components/Tooltip'
import { UserName } from '@/components/UserName'
import { Button } from '@/components/ui/button'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import { SearchInput } from '@/components/ui/search-input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tag } from '@/components/ui/tag'
import { Meter, RepeatPill, StatusStack } from '@/routes/experiments/ExperimentBars'
import { ExperimentFormDialog } from '@/routes/experiments/ExperimentFormDialog'
import { ExperimentsHeader } from '@/routes/experiments/ExperimentsHeader'
import {
  isMine,
  modelShortOf,
  pct,
  plural,
  stampOf,
  summarize,
  tasksetKeyOf,
  tasksetLabelOf,
  type ExperimentSummary,
} from '@/routes/experiments/stats'
import { loadFailure } from '@/routes/workflows/format'
import { TableSkeleton } from '@/routes/workflows/TableNote'
import type { ScoreConfig } from '@/api/queries/runs'
import { formatScore, isAccuracy, scoreTipOf } from '@/routes/runs/scoring'

type SortKey = 'name' | 'runs' | 'best' | 'cost' | 'last'

const ALL = '__all__'
const COLUMNS = 7

const usdTotal = (cost: number) =>
  cost ? `$${cost >= 100 ? cost.toFixed(0) : cost.toFixed(1)}` : '–'

/**
 * Groups for the Best sort: rows without a value last, pass
 * rates first, continuous scores grouped by range and unit.
 */
function bestGroupOf(summary: ExperimentSummary) {
  const scoring = summary.bestScoring
  if (summary.best === null || !scoring) return '9'
  if (isAccuracy(scoring)) return '0'
  return `1:${scoring.unit}:${scoring.reward_min}:${scoring.reward_max}`
}

function sortValue(summary: ExperimentSummary, key: SortKey): number | string {
  switch (key) {
    case 'name':
      return summary.experiment.name.toLowerCase()
    case 'runs':
      return summary.variants.length
    case 'best':
      return summary.best ?? -1
    case 'cost':
      return summary.cost
    case 'last': {
      const live = summary.running + summary.queued > 0 ? '1' : '0'
      return live + (summary.last ?? '')
    }
  }
}

function SortHead({
  label,
  sortKey,
  sort,
  onSort,
  tip,
  numeric,
}: {
  label: string
  sortKey: SortKey
  sort: { key: SortKey; dir: 'asc' | 'desc' }
  onSort: (key: SortKey) => void
  tip?: string
  numeric?: boolean
}) {
  const on = sort.key === sortKey
  const Arrow = sort.dir === 'asc' ? ArrowUp : ArrowDown
  return (
    <TableHead
      aria-sort={on ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
      className={numeric ? 'text-right' : undefined}
    >
      <button
        type="button"
        onClick={() => onSort(sortKey)}
        className={`inline-flex items-center gap-1 ${on ? 'font-semibold text-foreground' : ''}`}
      >
        {label}
        {tip && (
          <Tooltip label={tip}>
            <span
              tabIndex={0}
              role="img"
              aria-label={`${label}: ${tip}`}
              onClick={(event) => event.stopPropagation()}
              className="inline-flex cursor-help rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
            >
              <Info className="size-3.5" />
            </span>
          </Tooltip>
        )}
        {on && <Arrow aria-hidden className="size-3" />}
      </button>
    </TableHead>
  )
}

/** Best of a continuous-score taskset; hovering shows the scoring, aggregation and range. */
function BestScore({ scoring, value }: { scoring: ScoreConfig; value: number }) {
  return (
    <Tooltip label={scoreTipOf(scoring, null)}>
      <b tabIndex={0} className="cursor-help outline-none">
        {formatScore(scoring, value)}
      </b>
    </Tooltip>
  )
}

export function ExperimentListPage() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { data: me } = useMe()
  const experiments = useExperiments()
  const runs = useRuns()
  const names = useTaskSetNames()
  const [mine, setMine] = useState(false)
  const [taskset, setTaskset] = useState('')
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<{ key: SortKey; dir: 'asc' | 'desc' }>({
    key: 'last',
    dir: 'desc',
  })
  const [creating, setCreating] = useState(false)

  const summaries = useMemo(
    () => (experiments.data ?? []).map((e) => summarize(e, runs.data ?? [])),
    [experiments.data, runs.data],
  )
  const tasksetOptions = useMemo(() => {
    const labels = new Map<string, string>()
    for (const run of summaries.flatMap((s) => s.runs)) {
      labels.set(tasksetKeyOf(run), tasksetLabelOf(run, names))
    }
    return [...labels]
  }, [summaries, names])
  const labelOf = (key: string) => tasksetOptions.find(([k]) => k === key)?.[1] ?? key

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase()
    const email = me?.email ?? ''
    const list = summaries
      .filter((s) => !mine || isMine(s, email))
      .filter((s) => !taskset || s.tasksets.includes(taskset))
      .filter((s) => {
        const { name, owner, description } = s.experiment
        return !needle || `${name} ${owner} ${description}`.toLowerCase().includes(needle)
      })
    const sign = sort.dir === 'asc' ? 1 : -1
    return list.sort((a, b) => {
      // Best never compares values of different kinds: pass
      // rate rows first, then continuous scores by kind.
      if (sort.key === 'best') {
        const group = bestGroupOf(a).localeCompare(bestGroupOf(b))
        if (group) return group
      }
      const x = sortValue(a, sort.key)
      const y = sortValue(b, sort.key)
      const order = typeof x === 'string' ? x.localeCompare(y as string) : x - (y as number)
      return order * sign
    })
  }, [summaries, mine, taskset, query, sort, me])

  const onSort = (key: SortKey) =>
    setSort((current) =>
      current.key === key
        ? { key, dir: current.dir === 'desc' ? 'asc' : 'desc' }
        : { key, dir: key === 'name' ? 'asc' : 'desc' },
    )
  const maxRepeats = Math.max(1, ...shown.map((s) => s.runs.length))
  const pending = experiments.isPending || runs.isPending
  const failed = experiments.error ?? runs.error
  const emptyKey =
    summaries.length > 0
      ? 'experiments.listPage.empty'
      : me && me.role !== 'viewer'
        ? 'experiments.listPage.noExperiments'
        : 'experiments.listPage.noExperimentsViewer'

  return (
    <>
      <ExperimentsHeader
        title="Experiments"
        actions={
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden />
            New Experiment
          </Button>
        }
      />

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Segmented
          aria-label="Scope"
          value={mine ? 'mine' : 'all'}
          onValueChange={(value) => setMine(value === 'mine')}
        >
          <SegmentedItem value="all">All</SegmentedItem>
          <SegmentedItem value="mine">Mine</SegmentedItem>
        </Segmented>
        <Select value={taskset || ALL} onValueChange={(v) => setTaskset(v === ALL ? '' : v)}>
          <SelectTrigger aria-label="Taskset" className="w-[220px]">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All tasksets</SelectItem>
            {tasksetOptions.map(([key, label]) => (
              <SelectItem key={key} value={key}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <SearchInput
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onClear={() => setQuery('')}
          aria-label={t('experiments.listPage.searchLabel')}
          title={t('experiments.listPage.searchHint')}
          placeholder="Search experiments"
          autoComplete="off"
          className="w-[220px]"
        />
        <span className="ml-auto text-xs text-muted-foreground">
          {pending || failed ? '– of –' : `${shown.length} of ${summaries.length}`}
        </span>
      </div>

      {!pending && (failed || shown.length === 0) ? (
        <Empty>
          <EmptyTitle>{failed ? loadFailure(failed) : t(emptyKey)}</EmptyTitle>
        </Empty>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <SortHead label="Experiment" sortKey="name" sort={sort} onSort={onSort} />
              <TableHead>Owner</TableHead>
              <TableHead>Models</TableHead>
              <SortHead
                label="Runs"
                sortKey="runs"
                sort={sort}
                onSort={onSort}
                tip={t('experiments.listPage.runsTip')}
              />
              <SortHead
                label="Best"
                sortKey="best"
                sort={sort}
                onSort={onSort}
                tip={t('experiments.listPage.bestTip')}
                numeric
              />
              <SortHead
                label="Cost"
                sortKey="cost"
                sort={sort}
                onSort={onSort}
                tip={t('experiments.listPage.costTip')}
                numeric
              />
              <SortHead label="Activity" sortKey="last" sort={sort} onSort={onSort} />
            </TableRow>
          </TableHeader>
          <TableBody>
            {pending ? (
              <TableSkeleton colSpan={COLUMNS} />
            ) : (
              shown.map((s) => (
                <TableRow
                  key={s.experiment.id}
                  className="cursor-pointer"
                  onClick={() => void navigate(`/experiments/${s.experiment.id}`)}
                >
                  <TableCell className="min-w-[200px] whitespace-normal">
                    <b className="whitespace-nowrap">{s.experiment.name}</b>
                    <div
                      className="max-w-[260px] truncate text-xs text-muted-foreground"
                      title={s.experiment.description}
                    >
                      {s.experiment.description}
                    </div>
                  </TableCell>
                  <TableCell>
                    <span className="text-xs text-muted-foreground">
                      <UserName email={s.experiment.owner} short />
                    </span>
                    {s.people.length > 1 && (
                      <span className="ml-1 font-mono text-xs text-muted-foreground">
                        +{s.people.length - 1}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="max-w-[150px] whitespace-normal">
                    <div className="flex flex-wrap items-center gap-1">
                      {s.models.slice(0, 2).map((model) => (
                        <Tag key={model} className="max-w-full" title={model}>
                          <span className="min-w-0 truncate">{modelShortOf(model)}</span>
                        </Tag>
                      ))}
                      {s.models.length > 2 && (
                        <span className="text-xs text-muted-foreground">
                          +{s.models.length - 2}
                        </span>
                      )}
                    </div>
                  </TableCell>
                  <TableCell className="min-w-[120px] py-1.5">
                    <span className="font-mono tabular-nums">{s.variants.length}</span>{' '}
                    <span className="text-xs text-muted-foreground">
                      {plural(s.variants.length, 'run')} · {s.agents} {plural(s.agents, 'agent')}
                    </span>
                    <div className="text-xs text-muted-foreground">
                      {s.runs.length} {plural(s.runs.length, 'repeat')}
                      {s.failed > 0 && <span className="text-crit"> · {s.failed} failed</span>}
                    </div>
                    <StatusStack
                      counts={s.counts}
                      scale={s.runs.length / maxRepeats}
                      className="mt-1"
                    />
                  </TableCell>
                  <TableCell className="text-right font-mono tabular-nums">
                    {s.best === null ? (
                      <span className="text-xs text-muted-foreground">–</span>
                    ) : s.bestScoring && !isAccuracy(s.bestScoring) ? (
                      <BestScore scoring={s.bestScoring} value={s.best} />
                    ) : (
                      <b>{pct(s.best)}</b>
                    )}
                    {s.tasksets[0] && (
                      <div
                        className="ml-auto max-w-[208px] truncate font-sans text-xs text-muted-foreground"
                        title={labelOf(s.tasksets[0])}
                      >
                        {labelOf(s.tasksets[0])}
                        {s.tasksets.length > 1 && ` +${s.tasksets.length - 1}`}
                      </div>
                    )}
                  </TableCell>
                  <TableCell className="text-right font-mono tabular-nums">
                    {usdTotal(s.cost)}
                  </TableCell>
                  <TableCell className="min-w-[110px]">
                    {s.running + s.queued > 0 ? (
                      <>
                        <RepeatPill
                          status={s.running > 0 ? 'running' : 'queued'}
                          label={`${s.running} running · ${s.queued} queued`}
                          progress={s.progress}
                        />
                        <div className="mt-1 flex items-center gap-1.5">
                          <Meter value={s.progress} />
                          <span className="font-mono text-xs text-muted-foreground">
                            {pct(s.progress)}
                          </span>
                        </div>
                      </>
                    ) : (
                      <time className="font-mono text-xs text-muted-foreground">
                        {s.last ? stampOf(s.last) : '–'}
                      </time>
                    )}
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      )}

      {creating && (
        <ExperimentFormDialog
          mode="new"
          onClose={() => setCreating(false)}
          onCreated={(created) => void navigate(`/experiments/${created.id}`)}
        />
      )}
    </>
  )
}
