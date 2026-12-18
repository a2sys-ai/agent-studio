import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useParams } from 'react-router'

import {
  runtimeOf,
  useAgent,
  useAgentCommits,
  useRestoreAgent,
  useRuntimes,
  useSharedAgents,
} from '@/api/queries/agents'
import { useExperiment } from '@/api/queries/experiments'
import { useRuns } from '@/api/queries/runs'
import { useTaskSetNames } from '@/api/queries/taskSets'
import { RouterTextLink } from '@/components/RouterTextLink'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusPill } from '@/components/ui/status-pill'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tag } from '@/components/ui/tag'
import { scorePointsTextOf, scoreRatioOf, taskTotalOf } from '@/routes/runs/format'
import { EditAgentDialog, RemoveAgentDialog } from '@/routes/experiments/AgentDialogs'
import { RepeatPill } from '@/routes/experiments/ExperimentBars'
import { NotFoundPage } from '@/routes/NotFoundPage'
import { ExperimentsHeader } from '@/routes/experiments/ExperimentsHeader'
import { isMissing } from '@/routes/experiments/missing'
import { TasksetTag } from '@/routes/experiments/TasksetTag'
import {
  agentIdentityOf,
  benchmarkRunsOf,
  personOf,
  repeatNumberOf,
  startedOf,
  startOf,
  stampOf,
  tasksetLabelOf,
  variantLabelOf,
  variantsOf,
} from '@/routes/experiments/stats'
import { pathOfRun } from '@/routes/runs/paths'
import { formatScore, isAccuracy } from '@/routes/runs/scoring'

const RECENT = 5

const dayOf = (timestamp: string) => stampOf(timestamp).slice(0, 5)

function Section({
  title,
  aside,
  flush = false,
  children,
}: {
  title: string
  aside?: string
  flush?: boolean
  children: React.ReactNode
}) {
  return (
    <section className="overflow-hidden rounded-lg border bg-card">
      <div className="flex items-baseline justify-between gap-2 border-b px-4 py-3">
        <h2 className="text-[15px] font-semibold">{title}</h2>
        {aside && <span className="text-xs text-muted-foreground">{aside}</span>}
      </div>
      {flush ? children : <div className="p-4">{children}</div>}
    </section>
  )
}

const dash = (value: string) =>
  value ? (
    <span className="font-mono text-xs text-muted-foreground">{value}</span>
  ) : (
    <span className="text-muted-foreground">–</span>
  )

export function AgentPage() {
  const { t } = useTranslation()
  const { experimentId = '', agentId = '' } = useParams()
  const navigate = useNavigate()
  const { data: agent, isPending, error } = useAgent(experimentId, agentId)
  const { data: experiment } = useExperiment(experimentId)
  const { data: allRuns, error: runsError } = useRuns()
  const { data: runtimes } = useRuntimes()
  const runtime = agent ? runtimeOf(runtimes, agent.runtime) : undefined
  const byCommit = runtime?.requires_repo ?? Boolean(agent?.repo)
  const { data: commits, error: commitsError } = useAgentCommits(
    experimentId,
    agent && byCommit ? agent.id : '',
  )
  const names = useTaskSetNames()
  const restore = useRestoreAgent(experimentId)
  const { data: shared, error: sharedError } = useSharedAgents()
  const [dialog, setDialog] = useState<'edit' | 'remove' | null>(null)
  const overview = `/experiments/${experimentId}`
  const back = [
    { to: '/experiments', label: 'Experiments' },
    { to: overview, label: experiment?.name ?? 'Experiment' },
  ]

  if (!agent || agent.experiment_id !== experimentId) {
    if (!isPending && isMissing(error)) return <NotFoundPage />
    return (
      <>
        <ExperimentsHeader back={back} title="Agent" />
        {isPending ? (
          <Skeleton className="h-64" />
        ) : (
          <Empty>
            <EmptyTitle>Agent not found</EmptyTitle>
            {error?.message && <EmptyDescription>{error.message}</EmptyDescription>}
          </Empty>
        )}
      </>
    )
  }

  const archived = agent.archived_at !== null
  const mine = benchmarkRunsOf(allRuns ?? [], experimentId).filter((r) => r.agent_id === agent.id)
  const variants = variantsOf(mine)
  const repeats = mine.slice().sort((a, b) => startOf(b).localeCompare(startOf(a)))
  const links = shared?.find((a) => a.id === agent.id)?.links ?? []
  const others = links.filter((l) => l.experiment_id !== experimentId).length

  return (
    <>
      <ExperimentsHeader
        back={back}
        title={agent.name}
        status={
          <>
            {agent.labels.length > 0 && (
              <span className="flex flex-wrap gap-1">
                {agent.labels.map((label) => (
                  <Tag key={label} color="blue">
                    {label}
                  </Tag>
                ))}
              </span>
            )}
            {archived && <StatusPill tone="warn">Archived</StatusPill>}
          </>
        }
        description={
          <>
            <span className="font-mono">{agentIdentityOf(agent)}</span> <span>·</span>{' '}
            <RouterTextLink to={overview}>{experiment?.name ?? 'Experiment'}</RouterTextLink>{' '}
            {/* Before the link list arrives, use elsewhere is unknown. */}
            <span>
              {!shared
                ? sharedError
                  ? t('experiments.agentPage.usedHereOthersUnknown')
                  : t('experiments.agentPage.usedHereCheckingOthers')
                : others
                  ? t('experiments.agentPage.usedElsewhere', { count: others })
                  : t('experiments.agentPage.usedHere')}
            </span>
          </>
        }
        actions={
          <>
            <Button asChild variant="secondary" size="sm">
              <Link to={`${overview}/history?agent=${agent.id}`}>History</Link>
            </Button>
            {!archived && (
              <Button variant="secondary" size="sm" onClick={() => setDialog('edit')}>
                Edit
              </Button>
            )}
            <Button variant="destructive" size="sm" onClick={() => setDialog('remove')}>
              Remove
            </Button>
            {archived ? (
              <Button
                size="sm"
                disabled={restore.isPending}
                onClick={() => restore.mutate(agent.id)}
              >
                Restore
              </Button>
            ) : (
              <Button asChild size="sm">
                <Link
                  to={`/experiments/${agent.experiment_id}?add_runs=1&add_runs_agent=${agent.id}`}
                >
                  Add runs
                </Link>
              </Button>
            )}
          </>
        }
      />
      {agent.archived_at && (
        <Alert tone="warn" className="mb-3">
          <AlertDescription>
            {t('experiments.agentPage.archivedNotice', { day: dayOf(agent.archived_at) })}
          </AlertDescription>
        </Alert>
      )}
      {restore.error && (
        <Alert tone="crit" className="mb-3">
          <AlertDescription>{restore.error.message}</AlertDescription>
        </Alert>
      )}
      <div className="grid [grid-template-columns:minmax(0,1fr)_320px] items-start gap-4">
        <div className="flex min-w-0 flex-col gap-3">
          <Section title="Description">
            {agent.description ? (
              <p className="text-[13px]">{agent.description}</p>
            ) : (
              <p className="text-[13px] text-muted-foreground">
                {t('experiments.agentPage.noDescription')}
              </p>
            )}
          </Section>
          <Section
            title="Runs"
            aside={
              !allRuns
                ? t('experiments.agentPage.runsAsideUnknown')
                : repeats.length > RECENT
                  ? t('experiments.agentPage.runsAsideRecent', {
                      recent: RECENT,
                      total: repeats.length,
                    })
                  : t('experiments.agentPage.runsAside', { count: repeats.length })
            }
            flush
          >
            {!allRuns ? (
              // A Run list not received is not shown as no runs.
              <p className="p-4 text-[13px] text-muted-foreground">
                {runsError
                  ? t('experiments.agentPage.runsFailed', { message: runsError.message })
                  : t('experiments.agentPage.runsLoading')}
              </p>
            ) : repeats.length ? (
              <>
                <div className="overflow-hidden [&>[data-slot=table-container]]:rounded-none [&>[data-slot=table-container]]:border-0">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Run</TableHead>
                        <TableHead>Status</TableHead>
                        <TableHead className="text-right">Score</TableHead>
                        <TableHead className="text-right">Cost</TableHead>
                        <TableHead>Taskset</TableHead>
                        <TableHead>Started</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {repeats.slice(0, RECENT).map((run) => {
                        const variant = variants.find((v) => v.id === run.variant_id)!
                        return (
                          <TableRow
                            key={run.id}
                            className="cursor-pointer"
                            onClick={() => void navigate(pathOfRun(run))}
                          >
                            <TableCell className="py-2 whitespace-normal">
                              <div className="min-w-[120px] whitespace-normal">
                                <b className="font-semibold">{variantLabelOf(run)}</b>{' '}
                                <span className="font-mono text-xs text-muted-foreground">
                                  #{repeatNumberOf(variant, run)}
                                </span>
                              </div>
                            </TableCell>
                            <TableCell>
                              <RepeatPill status={run.status} />
                            </TableCell>
                            <TableCell className="text-right font-mono tabular-nums">
                              {run.status === 'queued'
                                ? '–'
                                : isAccuracy(run.scoring)
                                  ? `${scorePointsTextOf(run)}/${taskTotalOf(run)}`
                                  : formatScore(run.scoring, scoreRatioOf(run))}
                            </TableCell>
                            <TableCell className="text-right font-mono tabular-nums">
                              ${run.cost_usd.toFixed(2)}
                            </TableCell>
                            <TableCell>
                              <TasksetTag label={tasksetLabelOf(run, names)} />
                            </TableCell>
                            <TableCell className="font-mono text-xs text-muted-foreground">
                              {startedOf(run)}
                            </TableCell>
                          </TableRow>
                        )
                      })}
                    </TableBody>
                  </Table>
                </div>
                {repeats.length > RECENT && (
                  <div className="border-t px-4 py-3 text-center">
                    <RouterTextLink to={overview} arrow>
                      {t('experiments.agentPage.viewAll', { total: repeats.length })}
                    </RouterTextLink>
                  </div>
                )}
              </>
            ) : (
              <p className="p-4 text-[13px] text-muted-foreground">
                {t('experiments.agentPage.noRuns')}
              </p>
            )}
          </Section>
          {byCommit ? (
            <Section title="Version History" aside={t('experiments.agentPage.versionByCommit')}>
              <div>
                {commitsError && (
                  <p className="text-[13px] text-muted-foreground">
                    {t('experiments.agentPage.commitsFailed', { message: commitsError.message })}
                  </p>
                )}
                {(commits ?? []).map((commit, i) => (
                  <div
                    key={commit.sha}
                    className={`flex items-center gap-3 py-2 ${i ? 'border-t' : ''}`}
                  >
                    <Tag>{commit.sha.slice(0, 7)}</Tag>
                    <span className="min-w-0 flex-1 truncate text-[13px]">{commit.message}</span>
                    <time className="font-mono text-xs text-muted-foreground">
                      {commit.committed_at ? dayOf(commit.committed_at) : ''}
                    </time>
                  </div>
                ))}
              </div>
            </Section>
          ) : (
            <Section title="Version History" aside={t('experiments.agentPage.versionByNumber')}>
              <p className="text-[13px] text-muted-foreground">
                {t('experiments.agentPage.noCommitVersions')}
              </p>
            </Section>
          )}
        </div>
        <div className="flex min-w-0 flex-col gap-3">
          <Section title="Meta" flush>
            <KeyValue className="rounded-none border-0">
              <KeyValueRow label="runtime">{dash(agent.runtime)}</KeyValueRow>
              <KeyValueRow label="repo">{dash(agent.repo)}</KeyValueRow>
              <KeyValueRow label="branch">{dash(agent.branch)}</KeyValueRow>
              <KeyValueRow label="package_dir">{dash(agent.package_dir)}</KeyValueRow>
              <KeyValueRow label="entry_file">{dash(agent.entry_file)}</KeyValueRow>
              <KeyValueRow label={t('experiments.agentPage.creator')}>
                {personOf(agent.creator)}
              </KeyValueRow>
              <KeyValueRow label={t('experiments.agentPage.added')}>
                <time className="font-mono text-xs text-muted-foreground">
                  {dayOf(agent.created_at)}
                </time>
              </KeyValueRow>
            </KeyValue>
          </Section>
          <Section
            title="Experiments"
            aside={
              shared
                ? t('experiments.agentPage.experimentsAside', { count: links.length })
                : undefined
            }
            flush
          >
            {!shared && (
              <p className="p-4 text-[13px] text-muted-foreground">
                {sharedError
                  ? t('experiments.agentPage.agentsFailed', { message: sharedError.message })
                  : t('experiments.agentPage.agentsLoading')}
              </p>
            )}
            <div>
              {links.map((link, i) => {
                const current = link.experiment_id === experimentId
                return (
                  <div
                    key={link.experiment_id}
                    className={`flex items-center gap-2 px-4 py-2 ${i ? 'border-t' : ''}`}
                  >
                    {current ? (
                      <b className="min-w-0 truncate text-[13px] font-semibold">
                        {link.experiment_name}
                      </b>
                    ) : (
                      <RouterTextLink
                        to={`/experiments/${link.experiment_id}/agents/${agent.id}`}
                        className="min-w-0 truncate text-[13px]"
                      >
                        {link.experiment_name}
                      </RouterTextLink>
                    )}
                    {link.archived_at && <StatusPill tone="warn">Archived</StatusPill>}
                    <span className="ml-auto text-xs whitespace-nowrap text-muted-foreground">
                      {t(
                        current
                          ? 'experiments.agentPage.runCountCurrent'
                          : 'experiments.agentPage.runCount',
                        {
                          count: link.run_count,
                        },
                      )}
                    </span>
                  </div>
                )
              })}
            </div>
          </Section>
        </div>
      </div>

      {dialog === 'edit' && <EditAgentDialog agent={agent} onClose={() => setDialog(null)} />}
      {dialog === 'remove' && (
        <RemoveAgentDialog
          agent={agent}
          experimentName={experiment?.name ?? 'Experiment'}
          onClose={() => setDialog(null)}
          onRemoved={() => void navigate(overview)}
        />
      )}
    </>
  )
}
