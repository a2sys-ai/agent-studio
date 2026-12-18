import { useTranslation } from 'react-i18next'

import type { ModelUsage } from '@/api/queries/runs'
import { cn } from '@/lib/utils'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Hint, PanelBox } from '@/routes/runs/components/Section'
import { compact, costOf } from '@/routes/runs/format'
import { ShareBasisSelect } from '@/routes/runs/components/ShareBasisSelect'
import {
  callTotal,
  sharesOf,
  type ShareBasis,
  modelBar,
  recordedModels,
  UNRECORDED_LABEL,
} from '@/routes/runs/modelUsage'

/**
 * A run's share per serving model, drawn only for multi-model runs (`isMultiModel`).
 * Unknown serving models get their own row so no model's values are inflated.
 */
export function ModelUsagePanel({
  usage,
  basis,
  onBasisChange,
}: {
  usage: ModelUsage[]
  /** Share basis used by the Share column and the problem list bars */
  basis: ShareBasis
  onBasisChange: (basis: ShareBasis) => void
}) {
  const { t } = useTranslation()
  const models = recordedModels(usage)
  const shares = sharesOf(usage, basis)
  const total = {
    llm_calls: callTotal(usage),
    tokens_input: sumOf(usage, 'tokens_input'),
    tokens_cached: sumOf(usage, 'tokens_cached'),
    tokens_output: sumOf(usage, 'tokens_output'),
    cost_usd: sumOf(usage, 'cost_usd'),
  }
  return (
    <PanelBox
      title="Models"
      aside={t('runs.modelUsagePanel.aside')}
      right={<ShareBasisSelect value={basis} onChange={onBasisChange} />}
    >
      <Table className="tabular-nums">
        <TableHeader>
          <TableRow>
            <TableHead>Model</TableHead>
            <TableHead className="text-right">Calls</TableHead>
            <TableHead className="w-[22%]">Share</TableHead>
            <TableHead className="text-right">Input</TableHead>
            <TableHead className="text-right">Cached input</TableHead>
            <TableHead className="text-right">Output</TableHead>
            <TableHead className="text-right">Cost</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {usage.map((row) => {
            const share = shares?.get(row.model) ?? null
            return (
              <TableRow
                key={row.model ?? ''}
                className={cn(row.model === null && 'text-muted-foreground')}
              >
                <TableCell>
                  <span
                    aria-hidden
                    className={cn(
                      'mr-1.5 inline-block size-2 rounded-[2px]',
                      modelBar(models, row.model),
                    )}
                  />
                  {row.model === null ? (
                    UNRECORDED_LABEL
                  ) : (
                    <span className="font-mono text-xs">{row.model}</span>
                  )}
                </TableCell>
                <Num value={row.llm_calls} format={count} />
                <TableCell>
                  {share !== null && (
                    <span className="inline-flex items-center gap-2">
                      <span className="inline-flex h-1.5 w-[90px] overflow-hidden rounded-full bg-panel-3">
                        <i
                          className="h-full bg-chart-1"
                          style={{ width: `${(share * 100).toFixed(1)}%` }}
                        />
                      </span>
                      <span className="font-mono text-xs text-muted-foreground">
                        {`${(share * 100).toFixed(0)}%`}
                      </span>
                    </span>
                  )}
                </TableCell>
                <Num value={row.tokens_input} />
                <Num value={row.tokens_cached} />
                <Num value={row.tokens_output} />
                <TableCell className="text-right font-mono">
                  {row.cost_usd === null ? '—' : costOf(row.cost_usd)}
                </TableCell>
              </TableRow>
            )
          })}
          <TableRow className="font-semibold">
            <TableCell>Total</TableCell>
            <Num value={total.llm_calls} format={count} />
            <TableCell />
            <Num value={total.tokens_input} />
            <Num value={total.tokens_cached} />
            <Num value={total.tokens_output} />
            <TableCell className="text-right font-mono">
              {total.cost_usd === null ? '—' : costOf(total.cost_usd)}
            </TableCell>
          </TableRow>
        </TableBody>
      </Table>
      <Hint className="mt-2">{t('runs.modelUsagePanel.costNote')}</Hint>
    </PanelBox>
  )
}

/** Call counts are not shortened; unlike tokens, one run makes at most thousands of calls. */
const count = (value: number) => value.toLocaleString()

function Num({
  value,
  format = compact,
}: {
  value: number | null | undefined
  format?: (value: number) => string
}) {
  return (
    <TableCell className="text-right font-mono">
      {value === null || value === undefined ? '—' : format(value)}
    </TableCell>
  )
}

/**
 * Sum of one axis; empty when no cell has a value, since 0 would read an unreported axis as zero.
 */
function sumOf(
  usage: readonly ModelUsage[],
  axis: 'tokens_input' | 'tokens_cached' | 'tokens_output' | 'cost_usd',
) {
  const values = usage
    .map((row) => row[axis])
    .filter((value) => value !== null && value !== undefined)
  return values.length === 0 ? null : values.reduce((sum, value) => sum + value, 0)
}
