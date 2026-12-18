import { useTranslation } from 'react-i18next'

import type { ProblemDetail, RunDetail } from '@/api/queries/runs'
import type { TaskDefinition } from '@/api/queries/tasks'
import { CodePanel } from '@/components/ui/code-panel'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { TextLink } from '@/components/ui/link'
import { Skeleton } from '@/components/ui/skeleton'
import { asUtcDate } from '@/lib/date'
import { cn } from '@/lib/utils'
import { agentNameOf, shortStamp } from '@/routes/runs/format'
import { hint, mono, PanelBox } from '@/routes/runs/components/Section'
import { Fold } from '@/routes/runs/components/Fold'
import { clock } from '@/routes/runs/problem/state'
import { versionOf } from '@/routes/experiments/stats'

export function ProblemPanel({
  definition,
  isPending,
  runFailed,
  error,
}: {
  definition: TaskDefinition | null
  isPending: boolean
  runFailed: boolean
  error: Error | null
}) {
  const { t } = useTranslation()
  return (
    <PanelBox
      title="Problem"
      aside={
        <span className="inline-flex flex-wrap items-center gap-1">
          instruction.md
          {definition && (
            <>
              {' '}
              · <Provenance definition={definition} />
            </>
          )}
        </span>
      }
    >
      {runFailed ? (
        <p className={hint}>{t('runs.overviewPanels.runFailed')}</p>
      ) : isPending ? (
        <Skeleton className="h-40" />
      ) : definition === null ? (
        <p className={hint}>
          {t('runs.overviewPanels.definitionFailed', { message: error?.message ?? '' })}
        </p>
      ) : (
        <>
          <div className="text-[13px] leading-relaxed whitespace-pre-wrap">
            {definition.instruction}
          </div>
          {definition.solution != null && (
            <Fold
              className="mt-3"
              title={
                definition.solution_format === 'diff' ? 'Gold patch' : 'Gold solution · solve.sh'
              }
            >
              <CodePanel>
                {definition.solution_format === 'diff'
                  ? definition.solution.split('\n').map((line, index) => (
                      <span key={index} className={cn('block', diffTone(line))}>
                        {line}
                      </span>
                    ))
                  : definition.solution}
              </CodePanel>
            </Fold>
          )}
        </>
      )}
    </PanelBox>
  )
}

function diffTone(line: string) {
  if (line.startsWith('+') && !line.startsWith('+++')) return 'text-[oklch(0.84_0.14_145)]'
  if (line.startsWith('-') && !line.startsWith('---')) return 'text-(--code-error)'
  if (line.startsWith('@@')) return 'text-[oklch(0.8_0.13_250)]'
  return undefined
}

/**
 * Source of the shown definition, with its version since it may differ from the registry's.
 * Package tasks have no git coordinates, so only the version is shown.
 */
function Provenance({ definition }: { definition: TaskDefinition }) {
  const label = `${definition.dataset} ${definition.version}`
  if (!definition.git_url) return <span className="font-mono text-xs">{label}</span>
  if (!definition.git_url.startsWith('https://github.com/'))
    return (
      <span className="font-mono text-xs" title={label}>
        {definition.dataset}@{definition.git_commit_id.slice(0, 7)}
      </span>
    )
  const repo = definition.git_url.replace(/^https:\/\/github\.com\//, '').replace(/\.git$/, '')
  return (
    <TextLink
      external
      className="font-mono text-xs"
      title={label}
      href={`https://github.com/${repo}/tree/${definition.git_commit_id}/${definition.path}`}
    >
      {repo}@{definition.git_commit_id.slice(0, 7)}/{definition.path}
    </TextLink>
  )
}

export function TrialPanel({
  run,
  problem,
  taskset,
  isPending,
  error,
  live,
}: {
  run: RunDetail
  problem: ProblemDetail | null
  taskset: string
  isPending: boolean
  error: Error | null
  live: boolean
}) {
  const { t } = useTranslation()
  return (
    <PanelBox title="Trial" aside="result.json">
      {isPending ? (
        <Skeleton className="h-40" />
      ) : problem === null ? (
        // A missing file is normal while running, since trial outputs upload after the trial ends.
        // For a finished run the absence is a real problem, so the reason is shown as is.
        <p className={hint}>
          {live
            ? t('runs.overviewPanels.trialLive')
            : t('runs.overviewPanels.trialFailed', { message: error?.message ?? '' })}
        </p>
      ) : (
        <KeyValue>
          <KeyValueRow label="Trial">
            <span className={mono}>{problem.trial_name}</span>
          </KeyValueRow>
          <KeyValueRow label="Taskset" className="break-all">
            {taskset} <span className={hint}>{run.benchmark}</span>
          </KeyValueRow>
          <KeyValueRow label="Agent">
            <b>{agentNameOf(run)}</b>{' '}
            {versionOf(run) && <span className={mono}>@ {versionOf(run)}</span>}
          </KeyValueRow>
          <KeyValueRow label="Model">
            <span className={mono}>{problem.model ?? run.model}</span>
          </KeyValueRow>
          <KeyValueRow label="Provider">
            <span className={mono}>{problem.provider ?? '–'}</span>
          </KeyValueRow>
          <KeyValueRow label="Started">
            <Started problem={problem} run={run} />
          </KeyValueRow>
          <KeyValueRow label="Exception">
            <ExceptionCell problem={problem} />
          </KeyValueRow>
        </KeyValue>
      )}
    </PanelBox>
  )
}

function Started({ problem, run }: { problem: ProblemDetail; run: RunDetail }) {
  if (!problem.started_at) return <span className={mono}>–</span>
  const started = asUtcDate(problem.started_at)
  const offset = run.started_at
    ? Math.max(0, (started.getTime() - asUtcDate(run.started_at).getTime()) / 1000)
    : null
  return (
    <>
      <time className={mono}>{shortStamp(started)}</time>
      {offset !== null && <span className={`${hint} ml-1`}>+{clock(offset)}</span>}
    </>
  )
}

/**
 * No exception is a fact distinct from a missing value,
 * so it gets its own label apart from empty cells.
 */
function ExceptionCell({ problem }: { problem: ProblemDetail }) {
  const { t } = useTranslation()
  if (problem.exception == null)
    return (
      <span className={mono} title={t('runs.overviewPanels.exceptionUnknown')}>
        —
      </span>
    )
  if (!problem.exception)
    return (
      <span className={mono} title={t('runs.overviewPanels.exceptionNone')}>
        –
      </span>
    )
  return (
    <span className={mono} title={t('runs.overviewPanels.exceptionStopped')}>
      {problem.exception_type ?? 'exception'}
    </span>
  )
}
