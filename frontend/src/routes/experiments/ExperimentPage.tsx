import { useState } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router'

import { useExperiment } from '@/api/queries/experiments'
import { useRuns } from '@/api/queries/runs'
import { UserName } from '@/components/UserName'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { can, DISABLED_REASON } from '@/lib/access'
import { AddRunsDialog } from '@/routes/experiments/AddRunsDialog'
import { AddAgentDialog } from '@/routes/experiments/AgentDialogs'
import { AccessTab } from '@/routes/experiments/AccessTab'
import { CompareTab } from '@/routes/experiments/compare/CompareTab'
import { RepeatPill } from '@/routes/experiments/ExperimentBars'
import { DeleteExperimentDialog } from '@/routes/experiments/DeleteExperimentDialog'
import { ExperimentFormDialog } from '@/routes/experiments/ExperimentFormDialog'
import { NotFoundPage } from '@/routes/NotFoundPage'
import { ExperimentsHeader } from '@/routes/experiments/ExperimentsHeader'
import { isMissing } from '@/routes/experiments/missing'
import { useRunsPolling } from '@/routes/experiments/useRunsPolling'
import { HistoryTab } from '@/routes/experiments/HistoryTab'
import { OverviewTab, type AddedRuns } from '@/routes/experiments/OverviewTab'
import { plural, summarize } from '@/routes/experiments/stats'

const TABS = [
  { value: 'overview', label: 'Overview', suffix: '' },
  { value: 'compare', label: 'Compare', suffix: '/compare' },
  { value: 'history', label: 'History', suffix: '/history' },
  { value: 'access', label: 'Access', suffix: '/access' },
] as const

type Tab = (typeof TABS)[number]['value']

/** URL params that open Add runs; only these are removed on close. */
const ADD_RUNS_PARAMS = ['add_runs', 'from', 'add_runs_agent', 'add_runs_taskset']

export function ExperimentPage() {
  const { t } = useTranslation()
  const { experimentId = '' } = useParams()
  const { pathname } = useLocation()
  const navigate = useNavigate()
  // Add runs opens by URL from Duplicate, an agent detail or Use in New Experiment.
  // Other params (History's `agent`) stay while it opens and closes.
  const [params, setParams] = useSearchParams()
  const { data: experiment, isPending, error } = useExperiment(experimentId)
  const { data: runs, isSuccess: runsLoaded } = useRuns()
  const [dialog, setDialog] = useState<'agent' | 'settings' | 'delete' | null>(null)
  const tab: Tab = TABS.find((t) => t.suffix && pathname.endsWith(t.suffix))?.value ?? 'overview'
  const back = { to: '/experiments', label: 'Experiments' }
  useRunsPolling(experimentId)

  if (!experiment) {
    if (!isPending && isMissing(error)) return <NotFoundPage />
    return (
      <>
        <ExperimentsHeader back={back} title="Experiment" />
        {isPending ? (
          <Skeleton className="h-64" />
        ) : (
          <Empty>
            <EmptyTitle>Experiment not found</EmptyTitle>
            {error?.message && <EmptyDescription>{error.message}</EmptyDescription>}
          </Empty>
        )}
      </>
    )
  }

  const summary = summarize(experiment, runs ?? [])
  const editing = can(experiment, 'run') && can(experiment, 'edit')
  const whyEdit = editing ? undefined : t('experiments.page.editorsOnly')
  const close = () => setDialog(null)
  const closeRuns = () =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        for (const key of ADD_RUNS_PARAMS) next.delete(key)
        return next
      },
      { replace: true },
    )

  return (
    <>
      <ExperimentsHeader
        back={back}
        title={experiment.name}
        below={
          <div className="mt-2 flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
            <span>
              <UserName email={experiment.owner} short />
              {summary.people.length > 1 &&
                t('experiments.page.morePeople', { count: summary.people.length - 1 })}
            </span>
            {runsLoaded && (
              <>
                <span>·</span>
                <span>
                  {summary.variants.length} {plural(summary.variants.length, 'run')},{' '}
                  {summary.runs.length} {plural(summary.runs.length, 'repeat')}
                </span>
              </>
            )}
            {summary.running + summary.queued > 0 && (
              <RepeatPill
                status="running"
                progress={summary.running > 0 ? summary.progress : undefined}
              />
            )}
          </div>
        }
        description={experiment.description || undefined}
        actions={
          <>
            <Button
              variant="secondary"
              disabled={!editing}
              title={whyEdit}
              onClick={() => setDialog('agent')}
            >
              Add agent
            </Button>
            <Button
              disabled={!editing}
              title={whyEdit}
              onClick={() =>
                setParams((current) => {
                  const next = new URLSearchParams(current)
                  next.set('add_runs', '1')
                  return next
                })
              }
            >
              Add runs
            </Button>
            <Button
              variant="secondary"
              disabled={!editing}
              title={whyEdit}
              onClick={() => setDialog('settings')}
            >
              Settings
            </Button>
            <Button
              variant="destructive"
              disabled={!can(experiment, 'delete')}
              title={can(experiment, 'delete') ? undefined : DISABLED_REASON.delete}
              onClick={() => setDialog('delete')}
            >
              Delete
            </Button>
          </>
        }
      />

      {!editing && (
        <Alert className="mb-3">
          <AlertDescription>
            <Trans
              i18nKey="experiments.page.askOwner"
              components={{ owner: <UserName email={experiment.owner_email} /> }}
            />{' '}
            <Link className="underline" to={`/experiments/${experiment.id}/access`}>
              {t('experiments.page.viewAccess')}
            </Link>
          </AlertDescription>
        </Alert>
      )}
      <Tabs value={tab} activationMode="manual" className="mb-3">
        <TabsList aria-label="Experiment">
          {TABS.map((t) => (
            <TabsTrigger key={t.value} value={t.value} asChild>
              <Link to={`/experiments/${experiment.id}${t.suffix}`}>{t.label}</Link>
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {tab === 'overview' && <OverviewTab experiment={experiment} />}
      {tab === 'compare' && <CompareTab experiment={experiment} />}
      {tab === 'history' && <HistoryTab experiment={experiment} />}
      {tab === 'access' && <AccessTab experiment={experiment} />}

      {params.has('add_runs') && (
        <AddRunsDialog
          experiment={experiment}
          fromRunId={params.get('from') ?? undefined}
          agentId={params.get('add_runs_agent') ?? undefined}
          taskSetId={params.get('add_runs_taskset') ?? undefined}
          onClose={closeRuns}
          onAddAgent={() => {
            closeRuns()
            setDialog('agent')
          }}
          onStarted={(started) => {
            const addedRuns: AddedRuns = {
              ids: started.map((run) => run.id),
              message: t('experiments.page.runsStarted', {
                runs: t('experiments.page.runCount', {
                  count: new Set(started.map((run) => run.variant_id)).size,
                }),
                count: started.length,
              }),
            }
            void navigate(`/experiments/${experiment.id}`, { state: { addedRuns } })
          }}
        />
      )}
      {dialog === 'agent' && (
        <AddAgentDialog
          experiment={experiment}
          onClose={close}
          onLinked={(names) => {
            close()
            const addedAgents = t('experiments.page.agentsAdded', {
              count: names.length,
              names: names.join(', '),
            })
            void navigate(`/experiments/${experiment.id}`, { state: { addedAgents } })
          }}
        />
      )}
      {dialog === 'settings' && (
        <ExperimentFormDialog mode="settings" experiment={experiment} onClose={close} />
      )}
      {dialog === 'delete' && <DeleteExperimentDialog experiment={experiment} onClose={close} />}
    </>
  )
}
