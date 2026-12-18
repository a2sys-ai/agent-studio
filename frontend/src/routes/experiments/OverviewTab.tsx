import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useLocation, useNavigate } from 'react-router'

import { useMe } from '@/api/queries/auth'
import { useAgents, useCommitMessages, useRuntimes, type Agent } from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import { useRunProgress, useRuns, type RunSummary } from '@/api/queries/runs'
import { useTaskSetNames } from '@/api/queries/taskSets'
import { RouterTextLink } from '@/components/RouterTextLink'
import { Tooltip } from '@/components/Tooltip'
import { UserName } from '@/components/UserName'
import { Alert, AlertAction, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import { Filter } from '@/components/ui/filter'
import { SearchInput } from '@/components/ui/search-input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { StatusPill } from '@/components/ui/status-pill'
import { Switch } from '@/components/ui/switch'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'

import { useUserLabel } from '@/lib/userLabel'
import { cn } from '@/lib/utils'
import { durationOf, scorePointsTextOf, scoreRatioOf, taskTotalOf } from '@/routes/runs/format'
import {
  formatScore,
  formatScoreSpread,
  isAccuracy,
  SCORE_FILL,
  scorePositionOf,
  scoreToneOf,
} from '@/routes/runs/scoring'
import { BarRow, Meter, RepeatPill, StatusStack } from '@/routes/experiments/ExperimentBars'
import { TasksetTag } from '@/routes/experiments/TasksetTag'
import {
  benchmarkRunsOf,
  completedOf,
  countsOf,
  isFailed,
  isLive,
  mean,
  modelShortOf,
  pct,
  personOf,
  repeatNumberOf,
  runtimeKindOf,
  startedOf,
  startOf,
  stampOf,
  STATUS_ORDER,
  tasksetKeyOf,
  tasksetLabelOf,
  tasksetsOf,
  variantLabelOf,
  variantMeanOf,
  variantSdOf,
  variantsOf,
  versionOf,
  type Variant,
} from '@/routes/experiments/stats'
import { loadFailure } from '@/routes/workflows/format'
import { TableNote, TableSkeleton } from '@/routes/workflows/TableNote'
import { pathOfRun, runPath } from '@/routes/runs/paths'

const TOP = 10
const SUB = 'text-xs text-muted-foreground'
const META = 'font-mono text-xs text-muted-foreground'

function Section({
  title,
  small,
  children,
}: {
  title: string
  small?: string
  children?: React.ReactNode
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-[15px] font-semibold">
        {title}
        {small !== undefined && (
          <small className="ml-2 text-xs font-normal text-muted-foreground">{small}</small>
        )}
      </h2>
      {children}
    </div>
  )
}

function Box({ children }: { children: React.ReactNode }) {
  return <div className="rounded-lg border bg-card p-4">{children}</div>
}

type RunFilters = {
  query: string
  status: string[]
  agent: string[]
  model: string[]
  taskset: string[]
  tag: string[]
}
const NO_FILTERS: RunFilters = { query: '', status: [], agent: [], model: [], taskset: [], tag: [] }

function passes(f: RunFilters, run: RunSummary, statuses: string[], agent: Agent | undefined) {
  if (f.status.length && !statuses.some((s) => f.status.includes(s))) return false
  if (f.agent.length && !f.agent.includes(run.agent_id ?? '')) return false
  if (f.model.length && !f.model.includes(run.model)) return false
  if (f.taskset.length && !f.taskset.includes(tasksetKeyOf(run))) return false
  if (f.tag.length && !run.tags.some((t) => f.tag.includes(t))) return false
  const needle = f.query.trim().toLowerCase()
  if (!needle) return true
  return [
    variantLabelOf(run),
    run.agent_git_sha ?? '',
    run.agent_ref,
    agent?.repo ?? '',
    agent?.branch ?? '',
    run.run_by ?? '',
    ...run.tags,
  ]
    .join(' ')
    .toLowerCase()
    .includes(needle)
}

/** One running repeat; the finished problem count comes from the progress the run publishes. */
function LiveRow({ run, variant }: { run: RunSummary; variant: Variant }) {
  const { data: progress } = useRunProgress(run.id, run.status === 'running')
  const userLabel = useUserLabel()
  const total = progress?.total ?? taskTotalOf(run)
  const done = progress
    ? progress.trials.filter((t) => t.phase === 'done' || t.phase === 'cancelled').length
    : run.done
  const queued = run.status === 'queued'
  return (
    <BarRow
      label={`${variantLabelOf(run)} #${repeatNumberOf(variant, run)}`}
      sub={run.run_by ? userLabel(run.run_by, { short: true }) : undefined}
      value={total ? done / total : 0}
      text={queued ? 'queued' : `${done}/${total}`}
      tone={queued ? 'subtle' : 'primary'}
      to={pathOfRun(run)}
    />
  )
}

function Toggle({ on, onChange, label }: { on: boolean; onChange: () => void; label: string }) {
  return (
    <label className="inline-flex items-center gap-2 text-[13px]">
      <Switch checked={on} onCheckedChange={onChange} />
      {label}
    </label>
  )
}

/** Notice passed by Add runs; it goes away with the router state on navigation. */
export type AddedRuns = { ids: string[]; message: string }

export function OverviewTab({ experiment }: { experiment: Experiment }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { pathname, state } = useLocation()
  const flash = state as { addedRuns?: AddedRuns; addedAgents?: string } | null
  const added = flash?.addedRuns
  const notice = added?.message ?? flash?.addedAgents
  const isNew = (run: RunSummary) => added?.ids.includes(run.id) ?? false
  const { data: me } = useMe()
  const { data: allRuns, isPending: runsPending, error: runsError } = useRuns()
  const {
    data: active,
    isPending: activePending,
    error: activeError,
  } = useAgents(false, experiment.id)
  const {
    data: archived,
    isPending: archivedPending,
    error: archivedError,
  } = useAgents(true, experiment.id)
  const { data: runtimes } = useRuntimes()
  const names = useTaskSetNames()
  const agents = useMemo(
    () =>
      [...(active ?? []), ...(archived ?? [])].sort((a, b) =>
        a.created_at.localeCompare(b.created_at),
      ),
    [active, archived],
  )
  const messages = useCommitMessages(agents)
  const [boardTaskset, setBoardTaskset] = useState('')
  const [boardAll, setBoardAll] = useState(false)
  const [queueOpen, setQueueOpen] = useState(false)
  const [agentQuery, setAgentQuery] = useState('')
  const [agentSort, setAgentSort] = useState<'reg' | 'name' | 'runs'>('reg')
  const [grouped, setGrouped] = useState(false)
  const [hideFailed, setHideFailed] = useState(false)
  const [filters, setFilters] = useState<RunFilters>(NO_FILTERS)

  const runs = useMemo(
    () => benchmarkRunsOf(allRuns ?? [], experiment.id),
    [allRuns, experiment.id],
  )
  const variants = useMemo(() => variantsOf(runs), [runs])
  const variantOf = useMemo(() => {
    const byRun = new Map<string, Variant>()
    for (const variant of variants) for (const run of variant.repeats) byRun.set(run.id, variant)
    return byRun
  }, [variants])
  const tasksets = useMemo(() => tasksetsOf(runs), [runs])
  const labelOfTaskset = (key: string) => {
    const run = runs.find((r) => tasksetKeyOf(r) === key)
    return run ? tasksetLabelOf(run, names) : key
  }
  const pending = runsPending || activePending || archivedPending
  const failure = runsError ?? activeError ?? archivedError
  const agentById = useMemo(() => new Map(agents.map((a) => [a.id, a])), [agents])
  const agentName = (id: string | null) => agentById.get(id ?? '')?.name ?? '—'
  const messageOf = (run: RunSummary) =>
    run.agent_git_sha ? messages.get(run.agent_git_sha) : undefined

  // Best by agent: the Run with the highest mean per agent on the picked taskset.
  const ts = tasksets.includes(boardTaskset) ? boardTaskset : tasksets[0]
  const board = agents
    .map((agent) => {
      const own = variants.filter(
        (v) =>
          v.repeats[0].agent_id === agent.id &&
          tasksetKeyOf(v.repeats[0]) === ts &&
          completedOf(v).length > 0,
      )
      if (own.length === 0) return null
      const best = own.reduce((a, b) => ((variantMeanOf(b) ?? 0) > (variantMeanOf(a) ?? 0) ? b : a))
      return { agent, best, count: own.length }
    })
    .filter((row) => row !== null)
    .sort((a, b) => (variantMeanOf(b.best) ?? 0) - (variantMeanOf(a.best) ?? 0))
  // Decided by who registered the agent first, not who linked it to this Experiment (added_by).
  const mineOf = (agent: Agent) => !!me && agent.creator_email === me.email
  const boardRows = board
    .map((row, i) => ({ ...row, rank: i + 1 }))
    .filter((row) => boardAll || row.rank <= TOP || mineOf(row.agent))

  const live = runs.filter(isLive).sort((a, b) => startOf(b).localeCompare(startOf(a)))
  const running = live.filter((r) => r.status === 'running')
  const queued = live.filter((r) => r.status === 'queued')

  // Agents table; search and sorting appear past 10 rows.
  const many = agents.length > TOP
  const agentRows = agents
    .map((agent) => {
      const own = runs.filter((r) => r.agent_id === agent.id)
      return {
        agent,
        own,
        variants: new Set(own.map((r) => r.variant_id)).size,
        failed: own.filter(isFailed).length,
        // Oldest versions first, keyed by the full commit
        // sha (or version number) so messages can be found.
        versions: [
          ...new Map(
            own
              .slice()
              .sort((a, b) => startOf(a).localeCompare(startOf(b)))
              .map((r) => [r.agent_git_sha ?? r.agent_ref, versionOf(r)] as const),
          ),
        ].filter(([, label]) => label),
      }
    })
    .filter(({ agent }) => {
      const needle = agentQuery.trim().toLowerCase()
      return (
        !needle ||
        `${agent.name} ${agent.creator} ${agent.repo} ${agent.branch}`
          .toLowerCase()
          .includes(needle)
      )
    })
  if (agentSort === 'name') agentRows.sort((a, b) => a.agent.name.localeCompare(b.agent.name))
  if (agentSort === 'runs')
    agentRows.sort(
      (a, b) => b.own.length - a.own.length || a.agent.name.localeCompare(b.agent.name),
    )
  const maxAgentRepeats = Math.max(1, ...agentRows.map((row) => row.own.length))

  // Filter values of the Runs table; only filters with two or more values are shown.
  const options = (values: [string, string][]) =>
    [...new Map(values)].map(([value, label]) => ({ value, label }))
  const agentOptions = options(runs.map((r) => [r.agent_id ?? '', agentName(r.agent_id)]))
  const modelOptions = options(runs.map((r) => [r.model, modelShortOf(r.model)]))
  const tasksetOptions = options(runs.map((r) => [tasksetKeyOf(r), tasksetLabelOf(r, names)]))
  const tagOptions = options(
    runs.flatMap((r) => r.tags.map((t) => [t, t] as [string, string])),
  ).sort((a, b) => a.label.localeCompare(b.label))
  const filtering =
    filters.query !== '' ||
    [filters.status, filters.agent, filters.model, filters.taskset, filters.tag].some(
      (v) => v.length,
    )
  const set = (key: keyof RunFilters) => (value: string[]) =>
    setFilters((f) => ({ ...f, [key]: value }))

  const repeatsShown = runs
    .slice()
    .sort((a, b) => startOf(b).localeCompare(startOf(a)))
    .filter((run) => passes(filters, run, [run.status], agentById.get(run.agent_id ?? '')))
  const visible = hideFailed ? repeatsShown.filter((r) => !isFailed(r)) : repeatsShown
  const hidden = repeatsShown.length - visible.length
  const variantsShown = variants.filter((v) => {
    const statuses = v.repeats.map((r) => r.status)
    return v.repeats.some((r) => passes(filters, r, statuses, agentById.get(r.agent_id ?? '')))
  })
  const maxVariantRepeats = Math.max(1, ...variants.map((v) => v.repeats.length))

  return (
    <>
      {notice && (
        <div className="mb-4">
          <Alert tone="info">
            <AlertDescription>{notice}</AlertDescription>
            <AlertAction>
              <Button
                variant="ghost"
                size="xs"
                onClick={() => void navigate(pathname, { replace: true, state: null })}
              >
                Dismiss
              </Button>
            </AlertAction>
          </Alert>
        </div>
      )}
      {!pending && !failure && runs.length > 0 && (
        <div className="mb-4 grid [grid-template-columns:repeat(auto-fit,minmax(320px,1fr))] items-start gap-4">
          <Box>
            <div className="mb-3">
              <Section title="Best by agent" small={`${board.length} agents`}>
                <label className={`inline-flex min-w-0 items-center gap-2 ${SUB}`}>
                  Taskset
                  <Select value={ts} onValueChange={setBoardTaskset}>
                    <SelectTrigger size="sm" aria-label="Taskset" className="w-[280px]">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {tasksets.map((key) => (
                        <SelectItem key={key} value={key}>
                          {labelOfTaskset(key)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </label>
              </Section>
            </div>
            {board.length ? (
              boardRows.map(({ agent, best, count, rank }) => {
                const head = best.repeats[0]
                const subs = [
                  `@ ${versionOf(head)}`,
                  modelShortOf(head.model),
                  count > 1 ? `${count} runs` : '',
                  mineOf(agent) ? t('experiments.overviewTab.mine') : '',
                ].filter(Boolean)
                // Continuous-score tasksets draw the bar by
                // position in range and write values in their unit.
                const { scoring } = head
                const avg = variantMeanOf(best) ?? 0
                const sd = variantSdOf(best)
                return (
                  <BarRow
                    key={agent.id}
                    label={`${rank}. ${agent.name}`}
                    sub={subs.join(' · ')}
                    value={isAccuracy(scoring) ? avg : scorePositionOf(scoring, avg)}
                    sd={
                      isAccuracy(scoring) || !sd
                        ? sd
                        : scorePositionOf(scoring, scoring.reward_min + sd)
                    }
                    text={isAccuracy(scoring) ? undefined : formatScore(scoring, avg)}
                    mine={mineOf(agent)}
                    to={runPath(experiment.id, best.id)}
                  />
                )
              })
            ) : (
              <p className={SUB}>{t('experiments.overviewTab.noFinishedRuns')}</p>
            )}
            {board.length > TOP && (
              <div className="mt-1.5">
                <Button variant="ghost" size="xs" onClick={() => setBoardAll((v) => !v)}>
                  {boardAll
                    ? t('experiments.overviewTab.showTop')
                    : t('experiments.overviewTab.showAll', { total: board.length })}
                </Button>
              </div>
            )}
            <p className={`mt-2 ${SUB}`}>{t('experiments.overviewTab.boardNote')}</p>
          </Box>
          <Box>
            <div className="mb-3">
              <Section title="Running now">
                <span className={SUB}>
                  {live.length > 0 && `${running.length} running · ${queued.length} queued`}
                </span>
              </Section>
            </div>
            {running.length ? (
              running.map((run) => (
                <LiveRow key={run.id} run={run} variant={variantOf.get(run.id)!} />
              ))
            ) : (
              <p className={SUB}>
                {queued.length
                  ? t('experiments.overviewTab.noStarted')
                  : t('experiments.overviewTab.noRunning')}
              </p>
            )}
            {queued.length > 0 && (
              <>
                <div
                  className={`flex items-center justify-between gap-2 ${running.length ? 'mt-2 border-t pt-2' : ''}`}
                >
                  <span className={SUB}>
                    {t('experiments.overviewTab.queued', { count: queued.length })}
                  </span>
                  <Button variant="ghost" size="xs" onClick={() => setQueueOpen((v) => !v)}>
                    {queueOpen
                      ? t('experiments.overviewTab.hide')
                      : t('experiments.overviewTab.show')}
                  </Button>
                </div>
                {queueOpen &&
                  queued.map((run) => (
                    <LiveRow key={run.id} run={run} variant={variantOf.get(run.id)!} />
                  ))}
              </>
            )}
            {running.length > 0 && (
              <p className={`mt-2 ${SUB}`}>{t('experiments.overviewTab.liveNote')}</p>
            )}
          </Box>
        </div>
      )}

      <div className="mb-2">
        <Section
          title="Agents"
          small={t('experiments.overviewTab.agentsSummary', {
            total: active && archived ? agents.length : '–',
          })}
        >
          {many && (
            <div className="flex flex-wrap items-center gap-2">
              <SearchInput
                value={agentQuery}
                onChange={(event) => setAgentQuery(event.target.value)}
                onClear={() => setAgentQuery('')}
                aria-label={t('experiments.overviewTab.agentSearchLabel')}
                title={t('experiments.overviewTab.agentSearchHint')}
                placeholder="Search agents"
                className="w-[200px]"
              />
              <Select value={agentSort} onValueChange={(v) => setAgentSort(v as typeof agentSort)}>
                <SelectTrigger
                  aria-label={t('experiments.overviewTab.sortLabel')}
                  className="w-[150px]"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="reg">
                    {t('experiments.overviewTab.sortByRegistration')}
                  </SelectItem>
                  <SelectItem value="name">{t('experiments.overviewTab.sortByName')}</SelectItem>
                  <SelectItem value="runs">{t('experiments.overviewTab.sortByRepeats')}</SelectItem>
                </SelectContent>
              </Select>
              <span className={SUB}>
                {/* The table shows no rows until both lists arrive, so neither side is counted before. */}
                {active && archived ? `${agentRows.length} / ${agents.length}` : '– / –'}
              </span>
            </div>
          )}
        </Section>
      </div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Runtime</TableHead>
            <TableHead>Source</TableHead>
            <TableHead>
              Versions run{' '}
              <span className="font-normal text-muted-foreground">
                {t('experiments.overviewTab.recentVersions')}
              </span>
            </TableHead>
            <TableHead>Repeats</TableHead>
            <TableHead className="text-right">Runs</TableHead>
            <TableHead className="text-right">Failed</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {pending ? (
            <TableSkeleton colSpan={7} />
          ) : failure ? (
            <TableNote colSpan={7} title={loadFailure(failure)} />
          ) : agentRows.length === 0 ? (
            <TableRow>
              <TableCell colSpan={7} className="text-muted-foreground">
                {agents.length
                  ? t('experiments.overviewTab.noAgentsMatch')
                  : t('experiments.overviewTab.noAgents')}
              </TableCell>
            </TableRow>
          ) : (
            agentRows.map(({ agent, own, variants: count, failed, versions }) => {
              const latest = versions
                .slice(-3)
                .reverse()
                .map(([, label]) => label)
              const runtime = runtimes?.find((r) => r.name === agent.runtime)
              return (
                <TableRow key={agent.id}>
                  <TableCell className="whitespace-normal">
                    <RouterTextLink to={`/experiments/${experiment.id}/agents/${agent.id}`}>
                      <b>{agent.name}</b>
                    </RouterTextLink>{' '}
                    <span className={SUB}>{personOf(agent.creator)}</span>
                    {agent.archived_at && (
                      <>
                        {' '}
                        <StatusPill tone="warn">Archived</StatusPill>
                      </>
                    )}
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    {agent.runtime} <span className={SUB}>{runtime && runtimeKindOf(runtime)}</span>
                  </TableCell>
                  <TableCell className={`whitespace-normal ${META}`}>
                    {agent.repo ? `${agent.repo}@${agent.branch}` : '–'}
                  </TableCell>
                  <TableCell className={META}>
                    <Tooltip
                      label={versions
                        .map(([ref, label]) =>
                          messages.get(ref) ? `${label} ${messages.get(ref)}` : label,
                        )
                        .join('\n')}
                    >
                      <span>
                        {latest.join(', ') || '–'}
                        {versions.length > 3 && (
                          <span className={SUB}> +{versions.length - 3}</span>
                        )}
                      </span>
                    </Tooltip>
                  </TableCell>
                  <TableCell>
                    <span className="inline-block min-w-[2ch] text-right font-mono tabular-nums">
                      {own.length}
                    </span>{' '}
                    <StatusStack
                      counts={countsOf(own)}
                      scale={own.length / maxAgentRepeats}
                      width={96}
                    />
                  </TableCell>
                  <TableCell className="text-right font-mono tabular-nums">{count}</TableCell>
                  <TableCell
                    className={`text-right font-mono tabular-nums ${failed ? 'text-crit' : 'text-subtle'}`}
                  >
                    {failed || '–'}
                  </TableCell>
                </TableRow>
              )
            })
          )}
        </TableBody>
      </Table>

      <div className="mt-6 mb-2">
        <Section title="Runs">
          <div className="flex flex-wrap items-center gap-2">
            {runs.length > 0 && (
              <>
                <Filter
                  size="sm"
                  label="Status"
                  options={STATUS_ORDER.map((s) => ({ value: s, label: s }))}
                  value={filters.status}
                  onValueChange={set('status')}
                />
                {agentOptions.length > 1 && (
                  <Filter
                    size="sm"
                    label="Agent"
                    options={agentOptions}
                    value={filters.agent}
                    onValueChange={set('agent')}
                  />
                )}
                {modelOptions.length > 1 && (
                  <Filter
                    size="sm"
                    label="Model"
                    options={modelOptions}
                    value={filters.model}
                    onValueChange={set('model')}
                  />
                )}
                {tasksetOptions.length > 1 && (
                  <Filter
                    size="sm"
                    label="Taskset"
                    options={tasksetOptions}
                    value={filters.taskset}
                    onValueChange={set('taskset')}
                  />
                )}
                {tagOptions.length > 0 && (
                  <Filter
                    size="sm"
                    label="Tag"
                    options={tagOptions}
                    value={filters.tag}
                    onValueChange={set('tag')}
                  />
                )}
                <SearchInput
                  value={filters.query}
                  onChange={(event) => setFilters((f) => ({ ...f, query: event.target.value }))}
                  onClear={() => setFilters((f) => ({ ...f, query: '' }))}
                  aria-label={t('experiments.overviewTab.runSearchLabel')}
                  title={t('experiments.overviewTab.runSearchHint')}
                  placeholder="Search runs"
                  className="w-[200px]"
                />
                {filtering && (
                  <Button variant="ghost" size="xs" onClick={() => setFilters(NO_FILTERS)}>
                    Clear filters
                  </Button>
                )}
              </>
            )}
            <Toggle
              on={grouped}
              onChange={() => setGrouped((v) => !v)}
              label="Group by condition"
            />
            {!grouped && (
              <Toggle
                on={hideFailed}
                onChange={() => setHideFailed((v) => !v)}
                label={`Hide failed${hideFailed && hidden ? ` (${hidden})` : ''}`}
              />
            )}
          </div>
        </Section>
      </div>
      {pending ? (
        <Table>
          <TableBody>
            <TableSkeleton colSpan={9} />
          </TableBody>
        </Table>
      ) : failure ? (
        <Table>
          <TableBody>
            <TableNote colSpan={9} title={loadFailure(failure)} />
          </TableBody>
        </Table>
      ) : runs.length === 0 ? (
        <Empty>
          <EmptyTitle>{t('experiments.overviewTab.noRuns')}</EmptyTitle>
        </Empty>
      ) : grouped ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Run</TableHead>
              <TableHead>Taskset</TableHead>
              <TableHead>Repeats</TableHead>
              <TableHead className="text-right">Success (avg)</TableHead>
              <TableHead className="text-right">Cost / repeat</TableHead>
              <TableHead>Run by</TableHead>
              <TableHead>Started</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {variantsShown.length === 0 ? (
              <TableRow>
                <TableCell colSpan={7} className="text-muted-foreground">
                  {t('experiments.overviewTab.noRunsShown')}
                </TableCell>
              </TableRow>
            ) : (
              variantsShown.map((variant) => {
                const head = variant.repeats[0]
                const done = completedOf(variant)
                const avg = variantMeanOf(variant)
                const message = messageOf(head)
                const first = variant.repeats.map(startOf).sort()[0]
                const fresh = variant.repeats.some(isNew)
                return (
                  <TableRow
                    key={variant.id}
                    data-state={fresh ? 'selected' : undefined}
                    className={cn('cursor-pointer', fresh && 'bg-primary-weak')}
                    onClick={() => void navigate(runPath(experiment.id, variant.id))}
                  >
                    <RunNameCell name={variantLabelOf(head)} message={message} />
                    <TableCell>
                      <TasksetTag label={tasksetLabelOf(head, names)} className="max-w-[240px]" />
                    </TableCell>
                    <TableCell>
                      <span className="inline-block min-w-[2ch] text-right font-mono tabular-nums">
                        {variant.repeats.length}
                      </span>{' '}
                      <StatusStack
                        counts={countsOf(variant.repeats)}
                        scale={variant.repeats.length / maxVariantRepeats}
                        width={96}
                      />
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {avg === null ? (
                        '–'
                      ) : (
                        <>
                          {isAccuracy(head.scoring) ? pct(avg) : formatScore(head.scoring, avg)}
                          {done.length >= 2 && (
                            <span className={SUB}>
                              {' '}
                              ±{' '}
                              {isAccuracy(head.scoring)
                                ? (variantSdOf(variant) * 100).toFixed(1)
                                : formatScoreSpread(head.scoring, variantSdOf(variant))}
                            </span>
                          )}
                        </>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {done.length ? `$${mean(done.map((r) => r.cost_usd)).toFixed(2)}` : '–'}
                    </TableCell>
                    <TableCell className={SUB}>
                      {head.run_by && <UserName email={head.run_by} short />}
                    </TableCell>
                    <TableCell className={META}>{stampOf(first)}</TableCell>
                  </TableRow>
                )
              })
            )}
          </TableBody>
        </Table>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Run</TableHead>
              <TableHead>Taskset</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Score</TableHead>
              <TableHead>Success</TableHead>
              <TableHead className="text-right">Cost</TableHead>
              <TableHead className="text-right">Duration</TableHead>
              <TableHead>Run by</TableHead>
              <TableHead>Started</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {visible.length === 0 ? (
              <TableRow>
                <TableCell colSpan={9} className="text-muted-foreground">
                  {t('experiments.overviewTab.noRunsShown')}
                </TableCell>
              </TableRow>
            ) : (
              visible.map((run) => {
                const variant = variantOf.get(run.id)!
                const message = messageOf(run)
                const rate = scoreRatioOf(run)
                const waiting = run.status === 'queued'
                return (
                  <TableRow
                    key={run.id}
                    data-state={isNew(run) ? 'selected' : undefined}
                    className={cn('cursor-pointer', isNew(run) && 'bg-primary-weak')}
                    onClick={() => void navigate(pathOfRun(run))}
                  >
                    <RunNameCell
                      name={variantLabelOf(run)}
                      repeat={`#${repeatNumberOf(variant, run)}${variant.repeats.length > 1 ? ` / ${variant.repeats.length}` : ''}`}
                      message={message}
                    />
                    <TableCell>
                      <TasksetTag label={tasksetLabelOf(run, names)} className="max-w-[240px]" />
                    </TableCell>
                    <TableCell>
                      <RepeatPill status={run.status} />
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {waiting
                        ? '–'
                        : isAccuracy(run.scoring)
                          ? `${scorePointsTextOf(run)}/${taskTotalOf(run)}`
                          : formatScore(run.scoring, rate)}
                    </TableCell>
                    <TableCell>
                      {/* Continuous scores show only the bar, colored by position in range. */}
                      {!waiting &&
                        (isAccuracy(run.scoring) ? (
                          <div>
                            <Meter value={rate} tone="good" width={64} />
                          </div>
                        ) : (
                          <div>
                            <Meter
                              value={scorePositionOf(run.scoring, rate)}
                              fill={SCORE_FILL[scoreToneOf(run.scoring, rate)]}
                              width={64}
                            />
                          </div>
                        ))}
                      {isAccuracy(run.scoring) && (
                        <span className="font-mono tabular-nums">{waiting ? '–' : pct(rate)}</span>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      ${run.cost_usd.toFixed(2)}
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {durationOf(run)}
                    </TableCell>
                    <TableCell className={SUB}>
                      {run.run_by && <UserName email={run.run_by} short />}
                    </TableCell>
                    <TableCell className={META}>{startedOf(run)}</TableCell>
                  </TableRow>
                )
              })
            )}
          </TableBody>
        </Table>
      )}
      <p className={`mt-2 ${SUB}`}>
        {grouped
          ? t('experiments.overviewTab.groupedNote')
          : t('experiments.overviewTab.ungroupedNote')}
      </p>
    </>
  )
}

/** Caps the width at 300px so other columns do not wrap. */
function RunNameCell({
  name,
  repeat,
  message,
}: {
  name: string
  repeat?: string
  message?: string | null
}) {
  return (
    <TableCell className="w-[300px] max-w-[300px]">
      <div
        className="flex min-w-0 items-baseline gap-1"
        title={repeat ? `${name} ${repeat}` : name}
      >
        <b className="truncate">{name}</b>
        {repeat && <span className={`${META} shrink-0`}>{repeat}</span>}
      </div>
      {message && (
        <div className={`${SUB} truncate`} title={message}>
          {message}
        </div>
      )}
    </TableCell>
  )
}
