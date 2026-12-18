import { type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation, useParams } from 'react-router'

import { runtimeOf, useRuntimes } from '@/api/queries/agents'
import { useExperiment } from '@/api/queries/experiments'
import { useRollout, type Rollout } from '@/api/queries/rollouts'
import { useProblem, useRun, type RunDetail } from '@/api/queries/runs'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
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
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tag } from '@/components/ui/tag'
import { NotFoundPage } from '@/routes/NotFoundPage'
import { ExperimentsHeader } from '@/routes/experiments/ExperimentsHeader'
import { isMissing } from '@/routes/experiments/missing'
import { variantLabelOf } from '@/routes/experiments/stats'
import { LABEL_TASK } from '@/routes/fork/format'
import { ForkLineage } from '@/routes/fork/ForkLineage'
import { forkResultOf, isLiveFork, useForkTrial } from '@/routes/fork/lineage'
import { forkPath, repeatPath } from '@/routes/runs/paths'
import { taskName } from '@/routes/runs/format'
import { formatScore, isAccuracy } from '@/routes/runs/scoring'
import { useVariantRuns } from '@/routes/runs/variant'
import { TraceView } from '@/routes/trace/TraceView'

const TABS = [
  { value: 'overview', label: 'Overview' },
  { value: 'trace', label: 'Trace' },
] as const

/**
 * Screen of one fork: a single-task run continued from a step of the original trial.
 * The URL runId is the fork run.
 */
export function ForkPage() {
  const { t } = useTranslation()
  const { experimentId = '', runId = '' } = useParams()
  const { pathname } = useLocation()
  const tab = pathname.endsWith('/trace') ? 'trace' : 'overview'
  const { data: run, isPending, error } = useRun(runId)
  const { data: experiment } = useExperiment(experimentId)
  const rolloutQuery = useRollout(run?.rollout_id ?? null)
  const rollout = rolloutQuery.data ?? null

  if (!run || run.kind !== 'fork') {
    if (!isPending && isMissing(error)) return <NotFoundPage />
    return (
      <>
        <ExperimentsHeader
          title="Fork"
          back={[
            { to: '/experiments', label: 'Experiments' },
            { to: `/experiments/${experimentId}`, label: experiment?.name ?? 'Experiment' },
          ]}
        />
        {isPending ? (
          <Skeleton className="h-64" />
        ) : (
          <Empty>
            <EmptyTitle>Fork not found</EmptyTitle>
            {(error?.message ?? (run && t('fork.page.notFork'))) && (
              <EmptyDescription>{error?.message ?? t('fork.page.notFork')}</EmptyDescription>
            )}
          </Empty>
        )}
      </>
    )
  }
  return <Loaded run={run} rollout={rollout} rolloutError={rolloutQuery.error} tab={tab} />
}

function Loaded({
  run,
  rollout,
  rolloutError,
  tab,
}: {
  run: RunDetail
  rollout: Rollout | null
  rolloutError: Error | null
  tab: 'overview' | 'trace'
}) {
  const { t } = useTranslation()
  const place = { experiment_id: run.experiment_id, variant_id: run.variant_id }
  const { repeats } = useVariantRuns(run.variant_id)
  const { data: runtimes } = useRuntimes()
  const trial = useForkTrial(run, rollout)
  const task = rollout?.labels[LABEL_TASK] ?? run.task_names?.[0] ?? ''
  const { data: experiment } = useExperiment(run.experiment_id)
  const first = repeats[0] ?? run
  const back = [
    { to: '/experiments', label: 'Experiments' },
    { to: `/experiments/${run.experiment_id}`, label: experiment?.name ?? 'Experiment' },
    {
      to: repeatPath(run.experiment_id, run.variant_id, first.id),
      label: variantLabelOf(first),
      suffix: '#1',
    },
  ]
  const status = rollout ? forkResultOf(rollout, run.scoring) : null
  const model = rollout?.model ?? run.model
  const live = rollout ? isLiveFork(rollout) : true

  return (
    <>
      <ExperimentsHeader
        back={back}
        title={task ? taskName(task) : 'Fork'}
        status={status && <StatusPill tone={status.tone}>{status.label}</StatusPill>}
        below={
          <div className="mt-2 flex flex-wrap items-center gap-2 text-[13px]">
            <Tag color="violet">fork</Tag>
            <span>{variantLabelOf(repeats[0] ?? run)}</span>
            <span className="font-mono text-xs text-muted-foreground">{model}</span>
          </div>
        }
      />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-5">
        {run.rollout_id && <ForkLineage rolloutId={run.rollout_id} place={place} />}
        <Tabs value={tab} activationMode="manual" className="mb-3">
          <TabsList variant="underline" aria-label={t('fork.page.tabsLabel')}>
            {TABS.map((one) => (
              <TabsTrigger key={one.value} value={one.value} asChild>
                <Link to={forkPath(run.experiment_id, run.id, one.value)}>{one.label}</Link>
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        {tab === 'trace' ? (
          <TraceView
            runId={run.id}
            trial={trial ?? ''}
            live={live}
            forked
            collectsTrace={runtimeOf(runtimes, run.agent_runtime)?.collects_trace}
            runtime={run.agent_runtime}
            place={place}
            rolloutId={run.rollout_id}
          />
        ) : (
          <div className="grid grid-cols-[repeat(auto-fit,minmax(360px,1fr))] items-start gap-6">
            {rollout ? (
              <Outcome run={run} rollout={rollout} task={task} />
            ) : rolloutError ? (
              <p role="alert" className="text-[13px] text-crit">
                {t('fork.page.rolloutFailed', { message: rolloutError.message })}
              </p>
            ) : (
              <Skeleton className="h-40" />
            )}
            <Panel title="Trial" aside="result.json">
              <KeyValue>
                <KeyValueRow label="Trial">
                  <span className="font-mono text-xs">{trial ?? rollout?.id ?? '–'}</span>
                </KeyValueRow>
                <KeyValueRow label="Model">
                  <span className="font-mono text-xs">{model}</span>
                </KeyValueRow>
                <KeyValueRow label="Harness">
                  <span className="font-mono text-xs">{rollout?.harness ?? '–'}</span>
                </KeyValueRow>
                <KeyValueRow label="Strict">
                  <span className="font-mono text-xs">{strictOf(rollout) ? 'on' : 'off'}</span>
                </KeyValueRow>
              </KeyValue>
            </Panel>
          </div>
        )}
      </div>
    </>
  )
}

/**
 * Replay strict mode recorded in the fork spec, shaped
 * like `ForkSpec.to_dict` in the rollout layer.
 */
function strictOf(rollout: Rollout | null) {
  const replay = rollout?.spec?.replay
  return Boolean(replay && typeof replay === 'object' && (replay as { strict?: unknown }).strict)
}

function Outcome({ run, rollout, task }: { run: RunDetail; rollout: Rollout; task: string }) {
  const { t } = useTranslation()
  if (rollout.status === 'completed') return <Tests run={run} rollout={rollout} task={task} />
  if (rollout.status === 'failed') {
    return (
      <Panel title="Outcome">
        <Alert tone="crit">
          <AlertTitle>{rollout.failure?.kind ?? 'failed'}</AlertTitle>
          {rollout.failure?.message && (
            <AlertDescription>{rollout.failure.message}</AlertDescription>
          )}
        </Alert>
        <p className="mt-2 text-xs text-muted-foreground">{t('fork.page.replayFailed')}</p>
      </Panel>
    )
  }
  return (
    <Panel title="Outcome" aside={t('fork.page.notScored')}>
      <p className="text-xs text-muted-foreground">
        {rollout.status === 'queued' ? t('fork.page.queued') : t('fork.page.running')}
      </p>
    </Panel>
  )
}

/** Test results of a scored fork, read from the fork run's problem result. */
function Tests({ run, rollout, task }: { run: RunDetail; rollout: Rollout; task: string }) {
  const { t } = useTranslation()
  const problem = useProblem(run.id, task)
  const tests = problem.data?.tests ?? []
  const passed = tests.filter((test) => test.status === 'passed').length
  return (
    <Panel title="Outcome" aside={<span className="font-mono">verifier/ctrf.json</span>}>
      {problem.isPending ? (
        <Skeleton className="h-24" />
      ) : tests.length > 0 ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Test</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Time</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {tests.map((test) => (
              <TableRow key={test.name}>
                <TableCell className="font-mono text-xs">{test.name}</TableCell>
                <TableCell>
                  <StatusPill tone={test.status === 'passed' ? 'good' : 'crit'}>
                    {test.status}
                  </StatusPill>
                </TableCell>
                <TableCell className="text-right font-mono text-xs tabular-nums">
                  {test.duration_ms == null ? '–' : `${Math.round(test.duration_ms)} ms`}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : (
        <p className="text-xs text-muted-foreground">
          {problem.error ? problem.error.message : t('fork.page.noTests')}
        </p>
      )}
      <p className="mt-2 text-xs text-muted-foreground">
        reward{' '}
        {rollout.reward == null
          ? '–'
          : isAccuracy(run.scoring)
            ? rollout.reward
            : formatScore(run.scoring, rollout.reward)}{' '}
        · tests {problem.data ? `${passed} / ${tests.length}` : '– / –'} passed.{' '}
        {t('fork.page.sameVerifier')}
      </p>
    </Panel>
  )
}

/** One section: line under the title row, source text at the right, one border box inside. */
function Panel({
  title,
  aside,
  children,
}: {
  title: string
  aside?: ReactNode
  children: ReactNode
}) {
  return (
    <section className="min-w-0 overflow-hidden rounded-lg border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
        <h2 className="text-[14px] font-semibold">{title}</h2>
        {aside && <span className="text-xs text-muted-foreground">{aside}</span>}
      </div>
      <div className="p-4">{children}</div>
    </section>
  )
}
