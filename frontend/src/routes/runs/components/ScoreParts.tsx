import { Info } from 'lucide-react'

import type { ScoreConfig } from '@/api/queries/runs'
import { Tooltip } from '@/components/Tooltip'
import { cn } from '@/lib/utils'
import {
  SCORE_FILL,
  scorePositionOf,
  scoreTipOf,
  scoreTitleOf,
  scoreToneOf,
} from '@/routes/runs/scoring'

/**
 * Score heading: `Success rate` for pass-rate datasets, otherwise `Score` with an ⓘ
 * for scoring method (`scoring_method`), aggregation and range.
 */
export function ScoreHead({
  scoring,
  method,
  title,
}: {
  /** Score settings; empty while unknown before any Run, which gives the pass-rate heading. */
  scoring: ScoreConfig | null | undefined
  /**
   * Scoring method of the run (`RunSummary.scoring_method`); left out of the tooltip when unknown.
   */
  method: string | null | undefined
  /**
   * Heading for pass-rate datasets, which differs per screen, such as `Score` or `Success rate`.
   */
  title?: string
}) {
  if (!scoring || scoring.metric === 'accuracy')
    return <>{title ?? (scoring ? scoreTitleOf(scoring) : 'Success rate')}</>
  const tip = scoreTipOf(scoring, method)
  return (
    <span className="inline-flex items-center gap-1">
      Score
      <Tooltip label={tip} className="max-w-72">
        <span
          tabIndex={0}
          role="img"
          aria-label={`Score: ${tip}`}
          className="inline-flex cursor-help rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <Info className="size-3.5" />
        </span>
      </Tooltip>
    </span>
  )
}

/** Three-band color bar filled by position in range; empty without a value. */
export function ScoreMeter({
  scoring,
  value,
  className,
}: {
  scoring: ScoreConfig
  value: number | null
  className?: string
}) {
  return (
    <span
      aria-hidden
      className={cn('mt-2 flex h-1 overflow-hidden rounded-full bg-panel-3', className)}
    >
      {value != null && (
        <i
          className={SCORE_FILL[scoreToneOf(scoring, value)]}
          style={{ width: `${scorePositionOf(scoring, value) * 100}%` }}
        />
      )}
    </span>
  )
}
