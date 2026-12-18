import { Trans, useTranslation } from 'react-i18next'

import { useRollout } from '@/api/queries/rollouts'
import { RouterTextLink } from '@/components/RouterTextLink'
import { Tag } from '@/components/ui/tag'
import { kindLabelOf, problemPathOf, type ForkPlace } from '@/routes/fork/format'

/**
 * One line of fork lineage: original trial (or parent fork), fork point, edit, model,
 * replay result and stop reason.
 */
export function ForkLineage({ rolloutId, place }: { rolloutId: string; place?: ForkPlace }) {
  const { t } = useTranslation()
  const rollout = useRollout(rolloutId)
  const parent = useRollout(rollout.data?.forked_from?.rollout_id ?? null)
  const fork = rollout.data
  if (rollout.error) {
    return (
      <p role="alert" className="rounded-lg border bg-card px-4 py-3 text-[13px] text-crit">
        {t('fork.lineage.loadFailed', { message: rollout.error.message })}
      </p>
    )
  }
  if (!fork?.forked_from) return null
  const origin = parent.data ? problemPathOf(parent.data, place) : null
  const replay = fork.replay

  return (
    <p className="rounded-lg border bg-card px-4 py-3 text-[13px] leading-relaxed">
      <Tag color="violet" className="mr-1.5">
        fork
      </Tag>
      <Trans
        i18nKey={origin ? 'fork.lineage.fromTrial' : 'fork.lineage.fromRollout'}
        values={{
          step: fork.forked_from.step_id,
          part:
            fork.forked_from.part > 0
              ? t('fork.lineage.part', { part: fork.forked_from.part })
              : '',
          kind: kindLabelOf(fork.edit_kind),
          model: fork.model,
        }}
        components={{
          ...(origin && { origin: <RouterTextLink to={origin} /> }),
          kind: <span title={fork.edit_kind ?? 'none'} />,
          model: <span className="font-mono text-xs text-muted-foreground" />,
        }}
      />
      {replay?.mismatch_count ? (
        <Trans
          i18nKey="fork.lineage.replayDiverged"
          count={replay.mismatch_count}
          components={{ state: <span className="font-mono text-xs text-muted-foreground" /> }}
        />
      ) : replay?.status === 'matched' ? (
        <>
          , replay <span className="font-mono text-xs text-muted-foreground">matched</span>
        </>
      ) : null}
      {fork.failure && (
        <span className="text-crit">
          <Trans
            i18nKey="fork.lineage.stopped"
            values={{ kind: fork.failure.kind }}
            // The server's message goes in as a child element, not a value, so Trans never
            // reads `<...>` in it as markup.
            components={{
              kind: <span className="font-mono text-xs" />,
              message: <span>{fork.failure.message}</span>,
            }}
          />
        </span>
      )}
      .
    </p>
  )
}
