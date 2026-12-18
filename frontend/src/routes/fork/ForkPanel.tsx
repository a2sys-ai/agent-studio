import { Trans, useTranslation } from 'react-i18next'

import { useRollout, useRolloutForks, useTrialRollout, type Rollout } from '@/api/queries/rollouts'
import { useRunResults, type ScoreConfig } from '@/api/queries/runs'
import { RouterTextLink } from '@/components/RouterTextLink'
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
import { LABEL_RUN, LABEL_TRIAL, kindLabelOf, problemPathOf } from '@/routes/fork/format'
import { hint, mono, PanelBox } from '@/routes/runs/components/Section'
import { forkPath } from '@/routes/runs/paths'
import { formatScore, isAccuracy } from '@/routes/runs/scoring'

/** Status pill color; keys are the server's `RolloutStatus` values. */
const STATUS_TONE: Record<Rollout['status'], 'warn' | 'primary' | 'good' | 'crit'> = {
  queued: 'warn',
  running: 'primary',
  completed: 'good',
  failed: 'crit',
}

/**
 * Forks made directly from this trial, plus a link to its original when it is a fork.
 * Showing this panel never registers a rollout; opening the fork dialog does.
 */
export function ForkPanel({
  experimentId,
  variantId,
  runId,
  trial,
  live,
  scoring,
}: {
  experimentId: string
  variantId: string
  runId: string
  trial: string | null
  live: boolean
  scoring: ScoreConfig
}) {
  const { t } = useTranslation()
  const rollout = useTrialRollout(runId, trial)
  const forks = useRolloutForks(rollout.data?.id ?? null)
  const parent = useRollout(rollout.data?.forked_from?.rollout_id ?? null)

  let body
  if (!trial) body = <p className={hint}>{t('fork.panel.noTrial')}</p>
  else if (rollout.isPending) body = <Skeleton className="h-16" />
  else if (rollout.error)
    body = (
      <p className="text-[13px] text-crit">
        {t('fork.panel.loadFailed', { message: rollout.error.message })}
      </p>
    )
  else if (!rollout.data)
    body = <p className={hint}>{live ? t('fork.panel.forkAfterRun') : t('fork.panel.noForkYet')}</p>
  else {
    const parentPath = parent.data
      ? problemPathOf(parent.data, { experiment_id: experimentId, variant_id: variantId })
      : null
    body = (
      <>
        {rollout.data.forked_from && (
          <p className={`${hint} mb-2`}>
            <Trans
              i18nKey={parentPath ? 'fork.panel.forkOfTrial' : 'fork.panel.forkOfRollout'}
              values={{ step: rollout.data.forked_from.step_id }}
              components={{
                origin: parentPath ? (
                  <RouterTextLink to={parentPath} className="text-xs" />
                ) : (
                  <span />
                ),
              }}
            />
          </p>
        )}
        {forks.isPending ? (
          <Skeleton className="h-10" />
        ) : forks.error ? (
          <p className="text-[13px] text-crit">
            {t('fork.panel.listLoadFailed', { message: forks.error.message })}
          </p>
        ) : (forks.data ?? []).length === 0 ? (
          <p className={hint}>{t('fork.panel.noForks')}</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t('fork.panel.step')}</TableHead>
                <TableHead>{t('fork.panel.kind')}</TableHead>
                <TableHead>{t('fork.panel.status')}</TableHead>
                <TableHead className="text-right">{t('fork.panel.score')}</TableHead>
                <TableHead className="text-right">{t('fork.panel.mismatches')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(forks.data ?? []).map((fork) => (
                <ForkRow key={fork.id} fork={fork} experimentId={experimentId} scoring={scoring} />
              ))}
            </TableBody>
          </Table>
        )}
      </>
    )
  }

  return (
    <PanelBox title="Forks" aside={<span className={mono}>rollout</span>}>
      {body}
    </PanelBox>
  )
}

/**
 * Score of a fork: finished forks read the run's problem result, falling back to the rollout's
 * raw verifier `reward` until it can be read.
 */
function useForkScore(fork: Rollout) {
  const run = fork.labels[LABEL_RUN]
  const finished = fork.status === 'completed' || fork.status === 'failed'
  const results = useRunResults(run ?? '', Boolean(run) && finished)
  const result = results.data?.find((problem) => problem.trial_name === fork.labels[LABEL_TRIAL])
  if (result?.reward_hacking) {
    return {
      reward: result.reward ?? null,
      raw: result.raw_reward ?? null,
      check: result.reward_hacking,
    }
  }
  return { reward: results.isLoading ? null : fork.reward, raw: null, check: null }
}

function ForkRow({
  fork,
  experimentId,
  scoring,
}: {
  fork: Rollout
  experimentId: string
  scoring: ScoreConfig
}) {
  const { t } = useTranslation()
  const run = fork.labels[LABEL_RUN]
  const kind = fork.edit_kind ?? 'none'
  const score = useForkScore(fork)
  // Pass rates show the reward as is; continuous scores use the dataset's unit.
  const text = (value: number | null) =>
    value === null ? '-' : isAccuracy(scoring) ? value : formatScore(scoring, value)
  // For `not_applicable` the raw score is the score, so nothing is added.
  const verdict = score.check && score.check.outcome !== 'not_applicable' ? score.check : null
  return (
    <>
      <TableRow>
        <TableCell className={mono}>{fork.forked_from?.step_id}</TableCell>
        <TableCell title={kind}>
          {run ? (
            <RouterTextLink to={forkPath(experimentId, run)}>
              {kindLabelOf(fork.edit_kind)}
            </RouterTextLink>
          ) : (
            kindLabelOf(fork.edit_kind)
          )}
        </TableCell>
        <TableCell title={fork.failure?.message ?? ''}>
          <StatusPill tone={STATUS_TONE[fork.status]}>{fork.status}</StatusPill>
        </TableCell>
        <TableCell className="text-right font-mono tabular-nums">{text(score.reward)}</TableCell>
        <TableCell className="text-right font-mono tabular-nums">
          {fork.replay?.mismatch_count ?? '-'}
        </TableCell>
      </TableRow>
      {verdict && (
        <TableRow>
          <TableCell />
          <TableCell
            colSpan={4}
            className={`text-xs ${verdict.outcome === 'fail' ? 'text-crit' : 'text-muted-foreground'}`}
            title={verdict.reason}
          >
            {t('fork.panel.verdict', {
              outcome: verdict.outcome,
              raw: text(score.raw),
              reason: verdict.reason,
            })}
          </TableCell>
        </TableRow>
      )}
    </>
  )
}
