import type { ModelSegment, ModelUsage } from '@/api/queries/runs'
import { cn } from '@/lib/utils'
import { compact } from '@/routes/runs/format'
import {
  amountOf,
  modelBar,
  sharesOf,
  UNRECORDED_LABEL,
  type ShareBasis,
} from '@/routes/runs/modelUsage'

/**
 * Each serving model's share as one bar by `basis`; — when the amount is unknown.
 * Colors follow `models`, the screen's shared list, so they match across cells.
 */
export function ModelMixBar({
  models,
  usage,
  order,
  basis = 'calls',
  className,
}: {
  models: readonly string[]
  usage: readonly ModelUsage[] | null
  /** Serving model segments in call order; without it, shares are drawn per model */
  order?: readonly ModelSegment[] | null
  /** Basis of the shares; call count by default */
  basis?: ShareBasis
  className?: string
}) {
  if (order && order.length > 0 && basis === 'calls') {
    return <OrderedBar models={models} order={order} className={className} />
  }
  const shares = usage ? sharesOf(usage, basis) : null
  if (!usage || !shares) return <span className="text-subtle">—</span>
  // Stack in `models` order with the unknown share last, since the response's order varies
  // per trial and would not line up across bars.
  const rank = (model: string | null) => (model === null ? models.length : models.indexOf(model))
  const parts = usage
    .filter((row) => (shares.get(row.model) ?? 0) > 0)
    .sort((left, right) => rank(left.model) - rank(right.model))
  const title = parts
    .map(
      (row) =>
        `${row.model ?? UNRECORDED_LABEL}: ${row.llm_calls?.toLocaleString() ?? '—'} calls, in ${
          row.tokens_input == null ? '—' : compact(row.tokens_input)
        }, out ${row.tokens_output == null ? '—' : compact(row.tokens_output)}`,
    )
    .join('\n')
  return (
    <div
      role="img"
      aria-label={parts
        .map((row) => `${row.model ?? UNRECORDED_LABEL} ${amountLabel(row, basis)}`)
        .join(', ')}
      title={title}
      className={cn('flex h-2 w-36 overflow-hidden rounded bg-panel-3', className)}
    >
      {parts.map((row) => (
        <div
          key={row.model ?? ''}
          className={modelBar(models, row.model)}
          style={{ width: `${((shares.get(row.model) ?? 0) * 100).toFixed(1)}%` }}
        />
      ))}
    </div>
  )
}

/** Segments in call order; each width is its share of the trial's calls. */
function OrderedBar({
  models,
  order,
  className,
}: {
  models: readonly string[]
  order: readonly ModelSegment[]
  className?: string
}) {
  const total = order.reduce((sum, segment) => sum + segment.llm_calls, 0)
  const label = order
    .map((segment) => `${segment.model ?? UNRECORDED_LABEL} ${segment.llm_calls}`)
    .join(' → ')
  return (
    <div
      role="img"
      aria-label={label}
      title={label}
      className={cn('flex h-2 w-36 overflow-hidden rounded bg-panel-3', className)}
    >
      {order.map((segment, at) => (
        <div
          key={at}
          className={modelBar(models, segment.model)}
          style={{ width: `${((segment.llm_calls / total) * 100).toFixed(1)}%` }}
        />
      ))}
    </div>
  )
}

/** Amount for the basis: call counts as is, tokens shortened with M and K. */
export function amountLabel(row: ModelUsage, basis: ShareBasis) {
  const amount = amountOf(row, basis)
  if (amount === null) return '—'
  return basis === 'calls' ? amount.toLocaleString() : compact(amount)
}
