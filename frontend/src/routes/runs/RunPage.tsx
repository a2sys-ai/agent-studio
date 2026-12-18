import { useQueryClient } from '@tanstack/react-query'
import { MoreHorizontal } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, Navigate, useParams } from 'react-router'

import { ApiError } from '@/api/client'
import { useAgent, useCommitMessages } from '@/api/queries/agents'
import { useExperiment } from '@/api/queries/experiments'
import {
  isUnfinished,
  RUNNING_POLL_MS,
  RUNS_KEY,
  useAddRepeat,
  useRefreshRuns,
  useRun,
  useStopRun,
  useStopVariant,
  type RunSummary,
} from '@/api/queries/runs'
import { useTaskSetNames } from '@/api/queries/taskSets'
import { UserName } from '@/components/UserName'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuItemHint,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tag } from '@/components/ui/tag'
import { toast } from '@/components/ui/toast'
import { RepeatPill } from '@/routes/experiments/ExperimentBars'
import { NotFoundPage } from '@/routes/NotFoundPage'
import type { Crumb } from '@/layouts/crumbs'
import { NOT_CONFIGURED_REASON_KEY } from '@/routes/experiments/AddRunsDialog'
import { ExperimentsHeader } from '@/routes/experiments/ExperimentsHeader'
import { isMissing } from '@/routes/experiments/missing'
import {
  liveProgressOf,
  pct,
  startedOf,
  shortTasksetLabel,
  tasksetLabelOf,
  variantLabelOf,
  variantStatusOf,
} from '@/routes/experiments/stats'
import { useBundleDownload } from '@/routes/runs/components/useBundleDownload'
import { RunTagsEditor } from '@/routes/runs/components/RunTagsEditor'
import { scoreRatioOf } from '@/routes/runs/format'
import { repeatPath, runPath } from '@/routes/runs/paths'
import { RepeatView } from '@/routes/runs/RepeatView'
import { RunDeleteDialog } from '@/routes/runs/RunDeleteDialog'
import { RepeatDot, RunAllView } from '@/routes/runs/RunAllView'
import { useVariantRuns } from '@/routes/runs/variant'
import { EXPLAINED_DISABLED_ITEM } from '@/routes/workflows/lib/definition'
import { formatScore, isAccuracy } from '@/routes/runs/scoring'

/**
 * MAX_REPEATS in the server's `models/run.py`; beyond it the server rejects Add repeat with 422.
 */
const MAX_REPEATS = 10

/**
 * One Run (repeats of one condition): all repeats without `:runId`, one repeat with it.
 * Tags apply to every repeat; Delete on a repeat screen removes that repeat only.
 */
export function RunPage() {
  const { experimentId = '', variantId = '', runId } = useParams()
  const { repeats, forks, isPending, error } = useVariantRuns(variantId)
  const repeat = runId ? repeats.find((run) => run.id === runId) : undefined
  const { data: experiment } = useExperiment(experimentId)
  const back = [
    { to: '/experiments', label: 'Experiments' },
    { to: `/experiments/${experimentId}`, label: experiment?.name ?? 'Experiment' },
  ]
  // A repeat or Run that leaves the list was deleted, so go to the remaining Run or Compare.
  // Navigation after a delete is a transition, so the list update can render first.
  const key = `${variantId}/${runId ?? ''}`
  const found = repeats.length > 0 && (!runId || repeat !== undefined)
  const [shown, setShown] = useState<string | null>(null)
  if (found && shown !== key) setShown(key)

  if (!found) {
    if (shown === key && !isPending)
      return (
        <Navigate
          replace
          to={
            repeats.length > 0
              ? runPath(experimentId, variantId)
              : `/experiments/${experimentId}/compare`
          }
        />
      )
    if (!isPending && isMissing(error)) return <NotFoundPage />
    return (
      <>
        <ExperimentsHeader back={back} title="Run" />
        {isPending ? (
          <Skeleton className="h-64" />
        ) : (
          <Empty>
            <EmptyTitle>Run not found</EmptyTitle>
            {error?.message && <EmptyDescription>{error.message}</EmptyDescription>}
          </Empty>
        )}
      </>
    )
  }

  return (
    <RunScreen
      key={variantId}
      experimentId={experimentId}
      variantId={variantId}
      repeats={repeats}
      forks={forks}
      repeat={repeat}
      back={back}
    />
  )
}

function RunScreen({
  experimentId,
  variantId,
  repeats,
  forks,
  repeat,
  back,
}: {
  experimentId: string
  variantId: string
  repeats: RunSummary[]
  forks: RunSummary[]
  repeat: RunSummary | undefined
  back: Crumb[]
}) {
  const { t } = useTranslation()
  const first = repeats[0]
  const last = repeats.at(-1)!
  const number = repeat ? repeats.indexOf(repeat) + 1 : 0
  const runBy = (repeat ?? first).run_by
  // Conditions and the problem list exist only in the
  // detail; a repeat screen polls it to update status.
  const { data: detail } = useRun((repeat ?? first).id, { poll: Boolean(repeat) })
  const names = useTaskSetNames()
  const { data: agent } = useAgent(first.experiment_id, first.agent_id ?? '')
  const messages = useCommitMessages(agent ? [agent] : [])
  const message = first.agent_git_sha ? messages.get(first.agent_git_sha) : undefined
  const tasksetName = shortTasksetLabel(tasksetLabelOf(first, names))

  const [editingTags, setEditingTags] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const stopVariant = useStopVariant()
  const stopRun = useStopRun()
  const addRepeat = useAddRepeat()
  const refresh = useRefreshRuns()
  const queryClient = useQueryClient()
  const refreshRuns = refresh.mutate
  const bundle = useBundleDownload(
    repeat ? `/api/runs/${repeat.id}/bundle` : `/api/run-variants/${variantId}/bundle`,
  )
  const listStale =
    repeat !== undefined && detail?.id === repeat.id && detail.status !== repeat.status

  useEffect(() => {
    if (listStale) void queryClient.invalidateQueries({ queryKey: RUNS_KEY, exact: true })
  }, [listStale, queryClient])

  const watching = !repeat && repeats.some(isUnfinished)
  useEffect(() => {
    if (!watching) return
    const timer = setInterval(() => refreshRuns(repeats), RUNNING_POLL_MS)
    return () => clearInterval(timer)
  }, [watching, repeats, refreshRuns])

  const live = repeats.filter(isUnfinished)
  // The list is not polled; when the polled detail is newer, the header uses it.
  const current = repeat && detail?.id === repeat.id ? detail : repeat
  const status = current ? current.status : variantStatusOf({ id: variantId, repeats })
  const progress =
    status === 'running'
      ? current
        ? current.done / Math.max(1, detail?.task_names?.length ?? current.task_count ?? 1)
        : liveProgressOf(repeats)
      : undefined
  const tags = [...new Set(repeats.flatMap((run) => run.tags))]
  const full = repeats.length >= MAX_REPEATS
  const failure = stopVariant.error ?? stopRun.error ?? addRepeat.error
  const downloadRunData = () => {
    // The same id lets the started toast replace the
    // preparing one; failures show in an error dialog.
    const id = 'run-data-download'
    toast(t('runs.page.bundlePreparing'), { id })
    void bundle.download().then((started) => {
      if (started) toast(t('runs.page.bundleStarted'), { id })
      else toast.dismiss(id)
    })
  }

  const stop = () => {
    // Stop the open repeat if it is unfinished, otherwise every running repeat of the Run.
    if (current && isUnfinished(current)) stopRun.mutate(current.id)
    else stopVariant.mutate({ variantId, arg: undefined })
  }

  return (
    <>
      <ExperimentsHeader
        back={back}
        title={
          <>
            {variantLabelOf(first)}
            {repeat && (
              <span className="ml-2 font-mono text-base text-muted-foreground">#{number}</span>
            )}
          </>
        }
        status={<RepeatPill status={status} progress={progress} />}
        below={
          <div className="mt-2 flex flex-wrap items-center gap-2 text-[13px]">
            <span>{runBy && <UserName email={runBy} short />}</span>
            <span className="text-muted-foreground">·</span>
            <time className="font-mono text-xs text-muted-foreground">
              {startedOf(repeat ?? first)}
            </time>
            <Tag>{tasksetName}</Tag>
            {message && <span className="text-xs text-muted-foreground">{message}</span>}
            {editingTags ? (
              <RunTagsEditor
                variantId={variantId}
                tags={tags}
                onClose={() => setEditingTags(false)}
              />
            ) : (
              <>
                {tags.map((tag) => (
                  <Tag key={tag}>{tag}</Tag>
                ))}
                <Button
                  variant="outline"
                  size="xs"
                  aria-label={tags.length ? t('runs.page.editTags') : undefined}
                  onClick={() => setEditingTags(true)}
                >
                  {tags.length ? 'Edit' : '+ Tag'}
                </Button>
              </>
            )}
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center justify-end gap-2">
            {live.length > 0 && (
              <Button
                variant="warning"
                size="sm"
                title={t('runs.page.stopTitle')}
                disabled={stopVariant.isPending || stopRun.isPending}
                onClick={stop}
              >
                Stop
              </Button>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="secondary" size="icon-sm" aria-label="More actions">
                  <MoreHorizontal aria-hidden className="size-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="min-w-[200px]">
                <DropdownMenuItem
                  disabled={refresh.isPending}
                  onSelect={() => refresh.mutate(repeats)}
                >
                  Refresh status
                </DropdownMenuItem>
                <DropdownMenuItem
                  disabled={full || addRepeat.isPending}
                  title={full ? t('runs.page.repeatLimit', { max: MAX_REPEATS }) : undefined}
                  className={full ? EXPLAINED_DISABLED_ITEM : undefined}
                  onSelect={() => addRepeat.mutate({ variantId, arg: undefined })}
                >
                  Add repeat
                </DropdownMenuItem>
                <DropdownMenuItem asChild>
                  <Link to={`/experiments/${experimentId}?add_runs=1&from=${last.id}`}>
                    Duplicate
                  </Link>
                </DropdownMenuItem>
                <DropdownMenuItem disabled={bundle.pending} onSelect={downloadRunData}>
                  Download run data
                  <DropdownMenuItemHint>{t('runs.page.downloadHint')}</DropdownMenuItemHint>
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem variant="destructive" onSelect={() => setDeleting(true)}>
                  {repeat ? `Delete #${number}` : 'Delete'}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            {bundle.errorDialog}
          </div>
        }
      />

      <div className="grid gap-5" style={{ gridTemplateColumns: 'minmax(0, 1fr)' }}>
        {failure && (
          <Alert tone="crit">
            <AlertDescription>
              {failure instanceof ApiError && failure.code === 'not_configured'
                ? t(NOT_CONFIGURED_REASON_KEY)
                : failure.message}
            </AlertDescription>
          </Alert>
        )}
        <Tabs value={repeat ? repeat.id : 'all'} activationMode="manual" className="mb-3">
          <TabsList aria-label={t('runs.page.repeatsLabel')}>
            <TabsTrigger value="all" asChild>
              <Link to={runPath(experimentId, variantId)}>All · {repeats.length} repeats</Link>
            </TabsTrigger>
            {repeats.map((run, index) => (
              <TabsTrigger key={run.id} value={run.id} asChild>
                <Link to={repeatPath(experimentId, variantId, run.id)}>
                  <RepeatDot status={run.status} />#{index + 1}
                  {run.status === 'completed' && (
                    <span className="font-mono text-xs text-muted-foreground">
                      {isAccuracy(run.scoring)
                        ? pct(scoreRatioOf(run))
                        : formatScore(run.scoring, scoreRatioOf(run))}
                    </span>
                  )}
                </Link>
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        {repeat ? (
          detail ? (
            <RepeatView key={repeat.id} run={detail} forks={forks} tasksetName={tasksetName} />
          ) : (
            <Skeleton className="h-72" />
          )
        ) : (
          <RunAllView repeats={repeats} detail={detail ?? null} tasksetName={tasksetName} />
        )}
      </div>
      {deleting && (
        <RunDeleteDialog
          experimentId={experimentId}
          variantId={variantId}
          label={variantLabelOf(first)}
          repeats={repeats}
          forks={forks}
          repeat={repeat}
          number={number}
          onClose={() => setDeleting(false)}
        />
      )}
    </>
  )
}
