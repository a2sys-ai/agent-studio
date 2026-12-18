import { Navigate, useParams, useSearchParams } from 'react-router'

import { useRun } from '@/api/queries/runs'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { ExperimentsHeader } from '@/routes/experiments/ExperimentsHeader'
import { forkPath, pathOfRun, problemPath } from '@/routes/runs/paths'

/**
 * Old run address `/runs/{id}`, still used by existing links and bookmarks.
 * Redirects to the repeat (or Fork) screen, since only the run row knows the repeat and group.
 */
export function LegacyRunRedirect() {
  const { runId = '' } = useParams()
  const { data: run, isPending, error } = useRun(runId, { poll: false })
  if (run) return <Navigate replace to={pathOfRun(run)} />
  return <Waiting pending={isPending} message={error?.message} />
}

/**
 * Old problem address `/runs/{id}/problems/{task}`;
 * `?tab=trace` comes from the standalone Trace screen.
 */
export function LegacyProblemRedirect() {
  const { runId = '', instanceId = '' } = useParams()
  const [params] = useSearchParams()
  const { data: run, isPending, error } = useRun(runId, { poll: false })
  const trace = params.get('tab') === 'trace'
  if (run) {
    const to =
      run.kind === 'fork'
        ? forkPath(run.experiment_id, run.id, trace ? 'trace' : 'overview')
        : problemPath(run, instanceId, trace ? 'trace' : 'overview')
    return <Navigate replace to={to} />
  }
  return <Waiting pending={isPending} message={error?.message} />
}

function Waiting({ pending, message }: { pending: boolean; message?: string }) {
  return (
    <>
      <ExperimentsHeader back={{ to: '/experiments', label: 'Experiments' }} title="Run" />
      {pending ? (
        <Skeleton className="h-64" />
      ) : (
        <Empty>
          <EmptyTitle>Run not found</EmptyTitle>
          {message && <EmptyDescription>{message}</EmptyDescription>}
        </Empty>
      )}
    </>
  )
}
