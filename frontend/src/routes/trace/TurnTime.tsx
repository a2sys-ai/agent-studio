import { InfoIcon } from 'lucide-react'
import { useEffect, useRef, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'

import { Tooltip } from '@/components/Tooltip'
import { cn } from '@/lib/utils'
import { hitRate, percent } from '@/routes/runs/format'
import { FoldBox } from '@/routes/trace/FoldBox'
import { seconds, tokens, type TraceModel } from '@/routes/trace/format'
import { SpanKindTag } from '@/routes/trace/SpanKindTag'
import {
  callParts,
  isRunning,
  nextTurnSort,
  sortTurns,
  turnMetrics,
  turnTotals,
  turnCost,
  turnParts,
  type BarPart,
  type MetricUnit,
  type TurnMetrics,
  type TurnSort,
  type TurnSortKey,
} from '@/routes/trace/turnMetrics'

/**
 * Stages inside a model call are shades of the llm color (chart-1); time outside the model is gray.
 */
type Part = BarPart

const RUNNING_FILL: CSSProperties = {
  background:
    'repeating-linear-gradient(135deg, var(--chart-1) 0 4px, color-mix(in oklch, var(--chart-1) 35%, var(--card)) 4px 8px)',
}

const PART: Record<Part, { label: string; className: string; tipKey?: string }> = {
  queue: {
    label: 'Queue',
    className: 'bg-chart-1/30',
    tipKey: 'trace.turnTime.queueTip',
  },
  prefill: {
    label: 'Prefill',
    className: 'bg-chart-1/60',
    tipKey: 'trace.turnTime.prefillTip',
  },
  decode: { label: 'Decode', className: 'bg-chart-1', tipKey: 'trace.turnTime.decodeTip' },
  rest: {
    label: 'Gateway + network',
    className: 'bg-muted-foreground/50',
    tipKey: 'trace.turnTime.restTip',
  },
  model: {
    label: 'Model call',
    className: 'bg-chart-1',
    tipKey: 'trace.turnTime.modelTip',
  },
  tool: { label: 'tool', className: 'bg-chart-2', tipKey: 'trace.turnTime.toolTip' },
  other: {
    label: 'Other',
    className: 'bg-muted-foreground/30',
    tipKey: 'trace.turnTime.otherTip',
  },
  failed: { label: 'Failed', className: 'bg-crit' },
  running: { label: 'Running', className: '' },
}

const ORDER: Part[] = [
  'queue',
  'prefill',
  'decode',
  'model',
  'rest',
  'failed',
  'running',
  'tool',
  'other',
]

function Segment({ part, value }: { part: Part; value: number }) {
  return (
    <i
      data-part={part}
      title={`${PART[part].label} · ${seconds(value)}`}
      style={{ flex: `${value} 1 0`, ...(part === 'running' ? RUNNING_FILL : {}) }}
      className={cn('block h-full min-w-px', PART[part].className)}
    />
  )
}

/** Legend listing only the segments in the chart; with values, times follow the names. */
export function PartLegend({
  parts,
  values,
}: {
  parts: Part[]
  values?: Partial<Record<Part, number>>
}) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-muted-foreground">
      {ORDER.filter((part) => parts.includes(part)).map((part) => (
        <span key={part} className="inline-flex items-center gap-1.5 whitespace-nowrap">
          <i
            style={part === 'running' ? RUNNING_FILL : undefined}
            className={cn('inline-block size-2.5 shrink-0 rounded-[2px]', PART[part].className)}
          />
          {PART[part].label}
          {values?.[part] !== undefined && (
            <span className="font-mono tabular-nums">{seconds(values[part]!)}</span>
          )}
          {PART[part].tipKey && (
            <Tooltip label={t(PART[part].tipKey)} className="max-w-72">
              <button
                type="button"
                aria-label={t('trace.turnTime.partInfo', { part: PART[part].label })}
                className="inline-flex"
              >
                <InfoIcon aria-hidden className="size-3" />
              </button>
            </Tooltip>
          )}
        </span>
      ))}
    </div>
  )
}

/** One bar; width is a ratio of the column width. */
export function TurnBar({
  parts,
  width = 1,
  className,
}: {
  parts: Partial<Record<Part, number>>
  width?: number
  className?: string
}) {
  return (
    <span
      style={{ width: `${(width * 100).toFixed(1)}%` }}
      className={cn('flex h-2.5 min-w-0.5 gap-px overflow-hidden rounded-[2px]', className)}
    >
      {ORDER.filter((part) => (parts[part] ?? 0) > 0).map((part) => (
        <Segment key={part} part={part} value={parts[part]!} />
      ))}
    </span>
  )
}

const COLUMNS: { key: TurnSortKey; label: string; numeric?: boolean }[] = [
  { key: 'turn', label: 'Turn' },
  { key: 'duration', label: 'Duration' },
  { key: 'model', label: 'Model time', numeric: true },
  { key: 'input', label: 'Input', numeric: true },
  { key: 'cache', label: 'Cache', numeric: true },
  { key: 'output', label: 'Output', numeric: true },
  { key: 'cost', label: 'Cost', numeric: true },
]

const orDash = (value: number, show: (value: number) => string) => (value ? show(value) : '—')

/** Table with one row per turn or step; clicking a row selects that span. */
export function TurnTable({
  rows: metrics,
  unit,
  turnNames,
  totals,
  selected,
  onSelect,
  sort,
  onSort,
  live,
}: {
  rows: TurnMetrics[]
  unit: MetricUnit
  /** Turn names for step rows, given only with two or more turns */
  turnNames?: ReadonlyMap<string, string>
  /** Turn values the Total row sums */
  totals: TurnMetrics[]
  /** Span id of the selected row */
  selected: string | null
  onSelect: (spanId: string) => void
  sort: TurnSort
  onSort: (sort: TurnSort) => void
  live: boolean
}) {
  const { t } = useTranslation()
  const rows = sortTurns(metrics, sort)
  const picked = useRef<HTMLTableRowElement>(null)
  // Scroll to follow a row selected with ↑↓ when it is out of view.
  useEffect(() => {
    picked.current?.scrollIntoView?.({ block: 'nearest' })
  }, [selected])
  const longest = Math.max(...rows.map((row) => row.duration), 0)
  const total = turnTotals(totals)
  const used = new Set<Part>()
  for (const row of rows)
    for (const [part, value] of Object.entries(turnParts(row))) if (value) used.add(part as Part)

  const sortBy = (key: TurnSortKey) => onSort(nextTurnSort(sort, key))
  const mono = 'font-mono text-xs tabular-nums'
  const cell = 'border-b px-2.5 py-1 whitespace-nowrap'

  if (rows.length === 0) {
    return (
      <p className="px-1.5 py-2 text-xs text-muted-foreground">{t('trace.turnTime.noTurns')}</p>
    )
  }

  return (
    <div className="min-w-0">
      <div className="max-h-[480px] overflow-auto">
        <table
          aria-label={t('trace.turnTime.tableLabel')}
          className="w-full border-separate border-spacing-0 text-[13px]"
        >
          <thead>
            <tr>
              {COLUMNS.map((one) => (
                <th
                  key={one.key}
                  aria-sort={
                    sort.key === one.key ? (sort.dir === 1 ? 'ascending' : 'descending') : 'none'
                  }
                  className="sticky top-0 z-[1] border-b bg-card p-0 text-xs font-medium whitespace-nowrap text-muted-foreground"
                >
                  <button
                    type="button"
                    onClick={() => sortBy(one.key)}
                    className={cn(
                      'flex w-full items-center gap-1 px-2.5 py-2 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
                      one.numeric && 'justify-end',
                    )}
                  >
                    {one.key === 'turn' && unit === 'step' ? 'Step' : one.label}
                    {sort.key === one.key && <span aria-hidden>{sort.dir === 1 ? '↑' : '↓'}</span>}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const bad = row.turn.ok === false || row.failed > 0
              const pending = isRunning(row.turn, live)
              return (
                <tr
                  key={row.turn.span_id}
                  ref={row.turn.span_id === selected ? picked : undefined}
                  tabIndex={0}
                  aria-selected={row.turn.span_id === selected}
                  onClick={() => onSelect(row.turn.span_id)}
                  onKeyDown={(event) => event.key === 'Enter' && onSelect(row.turn.span_id)}
                  className={cn(
                    'cursor-pointer hover:bg-muted',
                    row.turn.span_id === selected && 'bg-primary-weak hover:bg-primary-weak',
                  )}
                >
                  <td className={cell}>
                    <span className={cn('font-mono text-xs', bad && 'text-crit')}>
                      {row.turn.name ||
                        (row.turn.kind === 'turn'
                          ? `turn ${totals.findIndex((one) => one.turn.span_id === row.turn.span_id) + 1}`
                          : `${row.turn.kind} ${row.index + 1}`)}
                    </span>
                    <div className="text-xs text-muted-foreground">
                      {turnNames?.has(row.turn.span_id) && `${turnNames.get(row.turn.span_id)} · `}
                      llm {row.llmCount} · tool {row.toolCount}
                      {row.subagentCount > 0 && ` · subagent ${row.subagentCount}`}
                    </div>
                  </td>
                  <td className={cn(cell, 'w-[44%] min-w-40')}>
                    <span className="grid grid-cols-[minmax(40px,1fr)_52px] items-center gap-2">
                      <TurnBar
                        parts={turnParts(row)}
                        width={longest ? row.duration / longest : 0}
                      />
                      <span className={cn(mono, 'text-right')}>
                        {pending ? '…' : seconds(row.duration)}
                      </span>
                    </span>
                  </td>
                  <td className={cn(cell, mono, 'text-right')}>{orDash(row.model, seconds)}</td>
                  <td className={cn(cell, mono, 'text-right')}>{orDash(row.input, tokens)}</td>
                  <td className={cn(cell, mono, 'text-right')}>
                    {percent(hitRate(row.cached, row.input))}
                  </td>
                  <td className={cn(cell, mono, 'text-right')}>{orDash(row.output, tokens)}</td>
                  <td className={cn(cell, mono, 'text-right')}>{turnCost(row.cost)}</td>
                </tr>
              )
            })}
          </tbody>
          <tfoot>
            <tr className="font-semibold">
              {[
                'Total',
                seconds(total.duration),
                seconds(total.model),
                tokens(total.input),
                percent(hitRate(total.cached, total.input)),
                tokens(total.output),
                `${total.costMissing && total.cost !== null ? '≥ ' : ''}${turnCost(total.cost)}`,
              ].map((text, index) => (
                <td
                  key={index}
                  title={
                    index === 6 && total.costMissing && total.cost !== null
                      ? t('trace.turnTime.costMissingTotal', { count: total.costMissing })
                      : undefined
                  }
                  className={cn(
                    'sticky bottom-0 border-t bg-card px-2.5 py-1.5 whitespace-nowrap',
                    index > 0 && cn(mono, 'text-right'),
                  )}
                >
                  {text}
                </td>
              ))}
            </tr>
          </tfoot>
        </table>
      </div>
      <div className="grid gap-2 border-t px-2 pt-3">
        <PartLegend parts={[...used]} />
        <p className="text-xs text-muted-foreground">{t('trace.turnTime.tableHint', { unit })}</p>
      </div>
    </div>
  )
}

/**
 * Time split in a turn detail; collapsed at first, expanded
 * it lays the turn's calls on a time axis one per row.
 */
export function TimeBreakdown({
  model,
  turn,
  live,
  onSelect,
}: {
  model: TraceModel
  turn: TurnMetrics['turn']
  live: boolean
  onSelect: (spanId: string) => void
}) {
  const row = turnMetrics(model, turn)
  return (
    <FoldBox
      title="Time breakdown"
      summary={`model ${seconds(row.model)} · tool ${seconds(row.tool)}`}
    >
      <CallsInTurn row={row} live={live} onSelect={onSelect} />
    </FoldBox>
  )
}

function CallsInTurn({
  row,
  live,
  onSelect,
}: {
  row: TurnMetrics
  live: boolean
  onSelect: (spanId: string) => void
}) {
  const { t } = useTranslation()
  const { turn, calls } = row
  const head = (aside?: string) => (
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <p className="text-xs font-semibold text-muted-foreground">Calls in this {turn.kind}</p>
      {aside && (
        <span className="font-mono text-xs text-muted-foreground tabular-nums">{aside}</span>
      )}
    </div>
  )
  if (calls.length === 0) {
    return (
      <div className="grid gap-2">
        {head()}
        <p className="text-xs text-muted-foreground">
          {turn.ok === false || turn.error
            ? t('trace.turnTime.endedBeforeReply', { kind: turn.kind })
            : t('trace.turnTime.noCalls', { kind: turn.kind })}
        </p>
      </div>
    )
  }
  const span = Math.max(row.duration, 1e-6)
  const used = new Set<Part>()
  const lines = calls.map((node) => {
    const running = isRunning(node, live)
    let parts: Partial<Record<Part, number>>
    if (node.kind === 'tool') parts = node.ok === false ? { failed: 1 } : { tool: 1 }
    else if (node.ok === false) parts = { failed: 1 }
    else if (running) parts = { running: 1 }
    else parts = callParts(node)
    for (const part of Object.keys(parts)) used.add(part as Part)
    // 막대는 turn(step) 시간 안으로 자른다. ATIF step 은 다음 step 의 첫 호출에서 끝나
    // tool 이 step 끝을 넘을 수 있다 (`turnMetrics` 의 clip 과 같다).
    const clip = (time: number) => Math.min(Math.max(time, turn.start), turn.end)
    const width = Math.max(0.6, ((clip(node.end) - clip(node.start)) / span) * 100)
    const left = Math.min(((clip(node.start) - turn.start) / span) * 100, 100 - width)
    // step 밖에서만 돈 호출은 줄을 두되 막대를 그리지 않는다.
    const outside = node.start > turn.end || node.end < turn.start
    return (
      <button
        key={node.span_id}
        type="button"
        onClick={() => onSelect(node.span_id)}
        className="grid grid-cols-[minmax(120px,30%)_minmax(0,1fr)_52px] items-center gap-2 rounded px-1 py-[3px] text-left hover:bg-muted max-sm:grid-cols-[96px_minmax(0,1fr)_44px]"
      >
        <span className="flex min-w-0 items-center gap-1.5">
          <SpanKindTag kind={node.kind} />
          <span title={node.name} className="truncate font-mono text-xs">
            {node.kind === 'llm' ? 'model call' : node.name}
          </span>
        </span>
        <span className="relative h-3 overflow-hidden rounded-[3px] bg-muted/60">
          {!outside && (
            <span
              style={{ left: `${left.toFixed(2)}%`, width: `${width.toFixed(2)}%` }}
              className="absolute inset-y-0 flex min-w-[3px] gap-px overflow-hidden rounded-[3px]"
            >
              {ORDER.filter((part) => (parts[part] ?? 0) > 0).map((part) => (
                <Segment key={part} part={part} value={parts[part]!} />
              ))}
            </span>
          )}
        </span>
        <span className="text-right font-mono text-xs text-muted-foreground tabular-nums">
          {running ? '…' : seconds(node.end - node.start)}
        </span>
      </button>
    )
  })
  return (
    <div className="grid gap-2">
      {head(
        `${seconds(row.duration)} · model ${seconds(row.model)} · tool ${seconds(row.tool)} · agent ${seconds(row.other)}`,
      )}
      <div className="grid gap-0.5 rounded-md border p-1.5">
        {lines}
        <div className="grid grid-cols-[minmax(120px,30%)_minmax(0,1fr)_52px] gap-2 px-1 max-sm:grid-cols-[96px_minmax(0,1fr)_44px]">
          <span />
          <span className="flex justify-between font-mono text-[11px] text-muted-foreground">
            <span>+0s</span>
            <span>+{seconds(row.duration / 2)}</span>
            <span>+{seconds(row.duration)}</span>
          </span>
          <span />
        </div>
      </div>
      <PartLegend parts={[...used]} />
      <p className="text-xs text-muted-foreground">
        {t('trace.turnTime.callsHint', { kind: turn.kind })}
      </p>
    </div>
  )
}

/**
 * One time split bar under the turn detail in the Workflows run Trace.
 * It uses the same bar (`turnParts`) and legend as the problem Trace table.
 */
export function TurnShare({ row }: { row: TurnMetrics }) {
  const parts = turnParts(row)
  return (
    <section aria-label="Time breakdown" className="mt-2 grid gap-2 rounded-lg border px-3 py-2.5">
      <p className="text-xs font-semibold text-muted-foreground">Time breakdown</p>
      <TurnBar parts={parts} />
      <PartLegend parts={Object.keys(parts) as Part[]} values={parts} />
    </section>
  )
}

/**
 * One line of turn totals for the whole conversation, noting turns without cost records.
 * Running turns not yet carrying a cost count as missing too.
 */
export function TurnsLine({ rows }: { rows: TurnMetrics[] }) {
  const { t } = useTranslation()
  const total = turnTotals(rows)
  const partial = total.costMissing > 0 && total.cost !== null
  return (
    <p
      aria-label={t('trace.turnTime.totalsLabel')}
      className="flex flex-wrap items-baseline gap-x-2 px-1 pb-2 text-xs text-muted-foreground"
    >
      <b className="font-semibold text-foreground">Turns</b>
      <span className="font-mono tabular-nums">
        {rows.length} · {seconds(total.duration)} · cache{' '}
        {percent(hitRate(total.cached, total.input))} · {partial ? '≥ ' : ''}
        {turnCost(total.cost)}
      </span>
      {total.costMissing > 0 && (
        <span>· {t('trace.turnTime.costMissing', { count: total.costMissing })}</span>
      )}
    </p>
  )
}
