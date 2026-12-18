import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  CheckIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  EllipsisIcon,
  MinusIcon,
  RotateCwIcon,
  XIcon,
} from 'lucide-react'

import type { SpanNode } from '@/api/queries/runs'
import { Skeleton } from '@/components/Skeleton'
import { cn } from '@/lib/utils'
import { UNRECORDED_LABEL } from '@/routes/runs/modelUsage'
import {
  axisMarks,
  hookMark,
  isLengthCut,
  isMultiModelTrace,
  isToolCall,
  LENGTH_CUT_BAR,
  lengthCutAncestry,
  MIN_BAR_PERCENT,
  rowName,
  spanBarClass,
  spanDuration,
  spanLabel,
  tickLabel,
  visibleRows,
  type TraceModel,
} from '@/routes/trace/format'
import { SpanKindTag } from '@/routes/trace/SpanKindTag'
import { useSpanNotes } from '@/routes/trace/spanNotes'

/**
 * Header, rows and skeleton share one grid; with flex, kind chips of different widths would shift
 * the track start per row and break time comparisons.
 */
const GRID = 'grid grid-cols-[18px_86px_18px_132px_1fr_58px] items-center gap-1.5'

/** Grid with name and duration only, no time bars; the name column extends over the track. */
const GRID_PLAIN = 'grid grid-cols-[18px_86px_18px_minmax(0,1fr)_58px] items-center gap-1.5'

/** One indent step (px), applied inside the chip column so later columns do not shift. */
const INDENT = 14

/**
 * The index is the waterfall: bars on a linear time axis with
 * tree indentation, so hierarchy and time read on one row.
 */
export function TraceTree({
  model,
  open,
  keep,
  selected,
  onSelect,
  emphasis = null,
  live = false,
  bars = true,
  emptyHint,
  turnNotes,
  turnCounts = false,
  outcomes = false,
}: {
  model: TraceModel
  open: ReadonlySet<string>
  /** Spans kept by `failed only`; null when the filter is off */
  keep: ReadonlySet<string> | null
  /** Spans of the highlighted serving model; other rows are dimmed. null leaves all as they are */
  emphasis?: ReadonlySet<string> | null
  selected: string | null
  onSelect: (spanId: string) => void
  live?: boolean
  /** Whether to draw time bars per row; without them only name and duration show */
  bars?: boolean
  emptyHint?: string
  /** Summary under root turn rows, keyed by span id; only the Agents conversation Trace sets it */
  turnNotes?: ReadonlyMap<string, string>
  /** Whether turn rows show their llm and tool call counts and failures after the name */
  turnCounts?: boolean
  /** Whether tool rows start with success, failure or no record */
  outcomes?: boolean
}) {
  const { t } = useTranslation()
  const groups = rootGroups(visibleRows(model, open, keep))
  // Finished spans can also have a null ok. Unfinished spans have no duration (end === start),
  // so only the latest-started of them shows an ellipsis.
  const pending = live ? lastUnsettled(model) : null
  // Turns and steps holding a call that hit the output
  // limit; their names stay orange even when folded.
  const holdsCut = lengthCutAncestry(model)

  return (
    <>
      {bars ? <TrackHeader total={model.total} /> : <PlainHeader />}
      {/* Minimap bars are buttons for the same spans, so this one gets a distinct name. */}
      <div role="group" aria-label={t('trace.tree.spanIndex')} className="min-h-0 overflow-y-auto">
        {groups.length === 0 && emptyHint && (
          <p className="p-2 text-xs text-muted-foreground">{emptyHint}</p>
        )}
        {groups.map((group, index) => (
          <div
            key={group[0].node.span_id}
            className={cn('py-0.5', index > 0 && 'mt-1 border-t pt-1.5')}
          >
            {group.map(({ node, depth }) => (
              <Row
                key={node.span_id}
                node={node}
                depth={depth}
                model={model}
                expanded={open.has(node.span_id)}
                selected={selected === node.span_id}
                dimmed={emphasis !== null && !emphasis.has(node.span_id)}
                pending={pending === node.span_id}
                holdsCut={holdsCut.has(node.span_id)}
                bars={bars}
                note={depth === 0 ? turnNotes?.get(node.span_id) : undefined}
                turnCounts={turnCounts}
                outcomes={outcomes}
                onSelect={onSelect}
              />
            ))}
          </div>
        ))}
      </div>
    </>
  )
}

/**
 * Group rows per root, since each prompt is a turn and without
 * boundaries the list would not show where a turn ends.
 */
function rootGroups(rows: { node: SpanNode; depth: number }[]) {
  const groups: (typeof rows)[] = []
  for (const row of rows) {
    if (row.depth === 0 || groups.length === 0) groups.push([row])
    else groups[groups.length - 1].push(row)
  }
  return groups
}

/** Label row; its fifth column aligns with the track, so the axis is drawn here. */
function TrackHeader({ total }: { total: number }) {
  const axis = useRef<HTMLSpanElement>(null)
  const [width, setWidth] = useState(0)

  useEffect(() => {
    const element = axis.current
    if (!element) return
    // The tick count derives from the width, so measure again when the handle narrows the index.
    const observer = new ResizeObserver(() => setWidth(element.getBoundingClientRect().width))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  // Width is 0 in jsdom and on first paint; drawing no ticks then would hide the axis.
  const marks = axisMarks(total, width || 200)

  return (
    <div className={cn(GRID, 'px-1 pb-[7px] text-xs text-muted-foreground')}>
      <span />
      <span />
      <span />
      <span className="min-w-0">span</span>
      <span
        ref={axis}
        className="relative h-3 min-w-0 after:absolute after:inset-x-0 after:-bottom-[3px] after:h-px after:bg-border after:content-['']"
      >
        {marks.map((at) => (
          <span
            key={at}
            style={{ left: `${((at / total) * 100).toFixed(2)}%` }}
            className={cn(
              'absolute top-0 font-mono whitespace-nowrap tabular-nums',
              // Narrow columns keep only the total, so align by value rather than by position
              at === total ? '-translate-x-full' : at === 0 ? '' : '-translate-x-1/2',
            )}
          >
            {tickLabel(at)}
          </span>
        ))}
      </span>
      <span className="text-right">duration</span>
    </div>
  )
}

function PlainHeader() {
  return (
    <div className={cn(GRID_PLAIN, 'px-1 pb-[7px] text-xs text-muted-foreground')}>
      <span />
      <span />
      <span />
      <span className="min-w-0">span</span>
      <span className="text-right">duration</span>
    </div>
  )
}

function Row({
  node,
  depth,
  model,
  expanded,
  selected,
  dimmed,
  pending,
  holdsCut,
  bars,
  note,
  turnCounts,
  outcomes,
  onSelect,
}: {
  node: SpanNode
  depth: number
  model: TraceModel
  expanded: boolean
  selected: boolean
  dimmed: boolean
  pending: boolean
  holdsCut: boolean
  bars: boolean
  note?: string
  turnCounts: boolean
  outcomes: boolean
  onSelect: (spanId: string) => void
}) {
  const { t } = useTranslation()
  const children = model.children.get(node.span_id) ?? []
  const summary = turnCounts && node.kind === 'turn' ? turnSummary(model, node) : null
  const failed = node.ok === false
  const cut = isLengthCut(node)
  const mark = hookMark(node)
  const repeat = model.repeated.has(node.span_id)
  const notes = useSpanNotes()
  const noted = notes?.title(node)
  const duration = node.end - node.start
  // Length is exaggerated to the minimum width, but the position is accurate.
  const left = model.total > 0 ? ((node.start - model.start) / model.total) * 100 : 0
  const width = model.total > 0 ? Math.max((duration / model.total) * 100, MIN_BAR_PERCENT) : 100

  return (
    <button
      type="button"
      onClick={() => onSelect(node.span_id)}
      title={`${spanLabel(node)} · ${spanDuration(node)}${cut ? ` · ${t('trace.tree.lengthCut')}` : ''}${node.inherited_from ? ` · ${t('trace.tree.inherited')}` : ''}${node.fork_point ? ` · ${t('trace.tree.forkPoint')}` : ''}${noted ? ` · ${noted}` : ''}`}
      className={cn(
        bars ? GRID : GRID_PLAIN,
        'w-full rounded-md px-1 py-[3px] text-left font-mono text-xs hover:bg-panel-3',
        selected && 'bg-primary-weak',
        // Truncated calls color background, name and bar like failures
        // but in orange; their turns and steps color only the name.
        cut && !selected && 'bg-warn-weak',
        (cut || holdsCut) && 'text-warn',
        // A dot alone is easy to miss in a long index, so text and bar are crit as well.
        failed && 'text-crit',
        // Inherited and other-model spans use the secondary text color; opacity would fail
        // 4.5:1 contrast. Placed after failure so failed inherited rows read as inherited.
        (node.inherited_from || dimmed) && 'text-muted-foreground',
      )}
    >
      <span className="flex justify-center text-muted-foreground">
        {outcomes && isToolCall(node.kind) && <Outcome ok={node.ok} />}
        {children.length > 0 &&
          (expanded ? (
            <ChevronDownIcon aria-hidden className="size-3" />
          ) : (
            <ChevronRightIcon aria-hidden className="size-3" />
          ))}
      </span>
      {/* Chip pushed by depth in a fixed column indents without moving the track. */}
      {/* Chips set their own color, so on dimmed rows they dim separately. */}
      <span
        style={{ paddingLeft: depth * INDENT }}
        className={cn('relative flex overflow-hidden whitespace-nowrap', dimmed && 'opacity-35')}
      >
        {depth > 0 && (
          <i
            aria-hidden
            style={{ left: (depth - 1) * INDENT + 2 }}
            className="pointer-events-none absolute top-1/2 size-2 -translate-y-full border-b border-l border-muted-foreground"
          />
        )}
        <SpanKindTag kind={node.kind} />
      </span>
      <span className="flex items-center justify-center gap-0.5">
        {failed && (
          <i title="failed · ok=false" className="size-[5px] shrink-0 rounded-full bg-crit" />
        )}
        {/* Same crit as the failure dot, told apart by shape; chosen so the mark stands out. */}
        {repeat && (
          <i title={t('trace.tree.repeatedCall')} className="shrink-0 text-crit">
            <RotateCwIcon aria-hidden className="size-3" />
          </i>
        )}
      </span>
      {/* Only the row opening a turn is bold, so group starts stand out. */}
      <span
        className={cn(
          'min-w-0 truncate',
          depth === 0 && 'font-semibold',
          mark && 'flex items-center gap-1.5',
          summary?.failed && 'text-crit',
        )}
      >
        {/* Multi-model traces mark llm rows with the model color, as in the minimap. */}
        {node.kind === 'llm' && isMultiModelTrace(model) && (
          <i
            title={node.served_model ?? UNRECORDED_LABEL}
            className={cn(
              'mr-1.5 inline-block size-2 rounded-full align-[1px]',
              spanBarClass(model, node),
            )}
          />
        )}
        {mark ? <span className="min-w-0 truncate">{rowName(node)}</span> : rowName(node)}
        {/* Shrink only the name so the result mark stays visible when the name truncates. */}
        {mark && (
          <span
            title={t('trace.tree.hookResult')}
            className="shrink-0 rounded-[3px] border border-foreground px-1 text-[10px] leading-[14px]"
          >
            {mark}
          </span>
        )}
        {notes?.marks(node)}
        {summary && (
          <span className="font-normal text-muted-foreground">
            {` · llm ${summary.llm} · tool ${summary.tool}`}
            {summary.failed && (
              <>
                {' · '}
                <b className="text-crit">failed</b>
              </>
            )}
          </span>
        )}
        {children.length > 0 && !expanded && (
          <span className="ml-1 rounded-[4px] bg-panel-3 px-1 text-muted-foreground tabular-nums">
            {children.length}
          </span>
        )}
      </span>
      {bars && (
        <span className="relative h-3.5 min-w-0 rounded-sm bg-panel-3">
          <i
            style={{ left: `${left.toFixed(2)}%`, width: `${width.toFixed(2)}%` }}
            className={cn(
              'absolute top-[2px] h-2.5 min-w-[2px] rounded-sm',
              failed ? 'bg-crit' : cut ? LENGTH_CUT_BAR : spanBarClass(model, node),
              dimmed && 'opacity-35',
            )}
          />
        </span>
      )}
      <span className="text-right text-muted-foreground tabular-nums">
        {pending ? (
          <EllipsisIcon
            aria-label={t('trace.tree.inProgress')}
            className="ml-auto inline-block size-3"
          />
        ) : (
          spanDuration(node)
        )}
      </span>
      {note && (
        <span className="col-start-4 col-end-[-1] text-muted-foreground tabular-nums">{note}</span>
      )}
    </button>
  )
}

/**
 * Loading state with the same columns and height as real rows, so nothing jumps when data arrives.
 */
export function TraceTreeSkeleton() {
  return (
    <div>
      {Array.from({ length: 9 }, (_, index) => (
        <div key={index} className={cn(GRID, 'px-1 py-[3px]')}>
          {Array.from({ length: 6 }, (_, cell) => (
            <Skeleton key={cell} className="h-[11px]" />
          ))}
        </div>
      ))}
    </div>
  )
}

function lastUnsettled(model: TraceModel) {
  let last: SpanNode | null = null
  for (const node of model.byId.values())
    if (node.ok === null && node.end === node.start && (last === null || node.start >= last.start))
      last = node
  return last?.span_id ?? null
}

function turnSummary(model: TraceModel, turn: SpanNode) {
  let llm = 0
  let tool = 0
  let failed = turn.ok === false
  const stack = [...(model.children.get(turn.span_id) ?? [])]
  for (let node = stack.pop(); node; node = stack.pop()) {
    if (node.kind === 'llm') llm += 1
    else if (isToolCall(node.kind)) tool += 1
    if (node.ok === false) failed = true
    stack.push(...(model.children.get(node.span_id) ?? []))
  }
  return { llm, tool, failed }
}

function Outcome({ ok }: { ok: boolean | null | undefined }) {
  const { t } = useTranslation()
  if (ok === true)
    return (
      <i title={t('trace.tree.succeeded')} className="text-good">
        <CheckIcon aria-label={t('trace.tree.succeeded')} className="size-3" />
      </i>
    )
  if (ok === false)
    return (
      <i title={t('trace.tree.failed')} className="text-crit">
        <XIcon aria-label={t('trace.tree.failed')} className="size-3" />
      </i>
    )
  return (
    <i title={t('trace.tree.noOutcome')} className="text-subtle">
      <MinusIcon aria-label={t('trace.tree.noOutcome')} className="size-3" />
    </i>
  )
}
