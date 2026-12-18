import { useTranslation } from 'react-i18next'

import type { CompareResult } from '@/api/queries/insights'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import { Tag } from '@/components/ui/tag'
import { cn } from '@/lib/utils'
import { Meter } from '@/routes/experiments/ExperimentBars'
import { H2 } from '@/routes/experiments/compare/parts'
import { SUB } from '@/routes/experiments/compare/labels'
import { groupNameOf, type CompareSetup } from '@/routes/experiments/compare/selection'
import { mean, pct, sd, startedOf, type Variant } from '@/routes/experiments/stats'
import {
  continuousScoringOf,
  formatScore,
  formatScoreSpread,
  scorePositionOf,
} from '@/routes/runs/scoring'

/** How much success rates vary across repeats in a group, from the compare response. */
export function StabilityTab({
  setup,
  compared,
  base,
  result,
}: {
  setup: CompareSetup
  compared: Variant[]
  base: Variant | null
  result: CompareResult | undefined
}) {
  const { t } = useTranslation()
  if (compared.length === 0)
    return (
      <>
        <H2 title="Stability" />
        <Empty>
          <EmptyTitle>{t('experiments.compare.pickInSummary')}</EmptyTitle>
        </Empty>
      </>
    )
  const ready = result?.groups.length === compared.length ? result : undefined
  const scope = (ready?.tasks ?? []).filter((row) => row.in_scope)
  // Continuous scores show the mean per-task reward deviation instead of mixed-result task counts.
  const scoring = continuousScoringOf(compared.flatMap((variant) => variant.repeats))
  const taskSpread = (index: number) => {
    const spreads = scope
      .map((row) =>
        (row.cells[index]?.trials ?? [])
          .map((trial) => trial.reward)
          .filter((reward): reward is number => reward != null),
      )
      .filter((rewards) => rewards.length > 1)
      .map(sd)
    return spreads.length ? mean(spreads) : null
  }
  return (
    <>
      <H2 title="Stability" small={`${compared.length} runs`} />
      <p className={`${SUB} mb-2`}>
        {scoring
          ? t('experiments.stabilityTab.scoreDescription')
          : t('experiments.stabilityTab.successDescription')}
      </p>
      <div className="flex flex-wrap items-start gap-3">
        {compared.map((variant, index) => {
          const group = ready?.groups[index]
          const runs = group?.runs ?? []
          const many = runs.length > 1
          const varying = scope.filter((row) => {
            const cell = row.cells[index]
            return cell && cell.success_rate > 0 && cell.success_rate < 1
          }).length
          const isBase = variant === base
          return (
            <div
              key={variant.id}
              className="w-[380px] max-w-full overflow-hidden rounded-lg border bg-card"
            >
              <div className="flex flex-wrap items-center gap-2 border-b bg-muted/50 px-4 py-2">
                <b className={cn('text-[13px]', isBase && 'text-primary')}>
                  {groupNameOf(setup, variant)}
                </b>
                {isBase && <Tag>Baseline</Tag>}
              </div>
              <dl className="grid grid-cols-3 gap-2 border-b px-4 py-3">
                {[
                  ['Repeats', group ? runs.length : '–'],
                  [
                    'Std dev',
                    many && group?.success_std !== null && group?.success_std !== undefined
                      ? scoring
                        ? formatScoreSpread(scoring, group.success_std)
                        : `${(group.success_std * 100).toFixed(1)}%p`
                      : '—',
                  ],
                  scoring
                    ? [
                        'Task spread',
                        many && taskSpread(index) !== null
                          ? formatScoreSpread(scoring, taskSpread(index)!)
                          : '—',
                      ]
                    : ['Varying tasks', many ? `${varying}/${scope.length}` : '—'],
                ].map(([label, value]) => (
                  <div key={label} className="min-w-0">
                    <dt className="text-xs text-muted-foreground">{label}</dt>
                    <dd className="mt-1 font-mono text-[15px] font-semibold tabular-nums">
                      {value}
                    </dd>
                  </div>
                ))}
              </dl>
              <div className="grid gap-1.5 px-4 py-3">
                {runs.map((score) => {
                  const n = variant.repeats.findIndex((run) => run.id === score.id)
                  const run = variant.repeats[n]
                  return (
                    <div
                      key={score.id}
                      className="grid grid-cols-[minmax(0,1fr)_120px_48px] items-center gap-2 text-xs"
                    >
                      <span>
                        #{n + 1}{' '}
                        <time className="text-muted-foreground">{run ? startedOf(run) : ''}</time>
                      </span>
                      <Meter
                        value={
                          scoring
                            ? scorePositionOf(scoring, score.success_rate ?? 0)
                            : (score.success_rate ?? 0)
                        }
                        width={120}
                      />
                      <span className="text-right font-mono">
                        {score.success_rate === null || score.success_rate === undefined
                          ? '–'
                          : scoring
                            ? formatScore(scoring, score.success_rate)
                            : pct(score.success_rate)}
                      </span>
                    </div>
                  )
                })}
                {group && !many && (
                  <p className={`${SUB} mt-1`}>{t('experiments.stabilityTab.singleRepeat')}</p>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </>
  )
}
