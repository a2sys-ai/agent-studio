import type { SpanNode } from '@/api/queries/runs'
import { Tooltip } from '@/components/Tooltip'
import { cn } from '@/lib/utils'
import { modelBar, UNRECORDED_LABEL } from '@/routes/runs/modelUsage'
import {
  barClass,
  isLengthCut,
  isMessage,
  isMultiModelTrace,
  isToolCall,
  LENGTH_CUT_BAR,
  LENGTH_CUT_TIP,
  seconds,
  spanBarClass,
  spanLabel,
  type TraceModel,
} from '@/routes/trace/format'

/** Height of one lane (px): an 8px bar plus a 2px gap. */
const LANE = 10

/** Keys of llm lanes; split per model only in multi-model traces. An unknown model is null. */
function llmLanes(model: TraceModel): (string | null)[] {
  if (!isMultiModelTrace(model)) return [null]
  const unrecorded = model.ordered.some((node) => node.kind === 'llm' && !node.served_model)
  return unrecorded ? [...model.served, null] : model.served
}

/**
 * Each kind gets its own lane, since `turn` and `step` span their children.
 * Multi-model traces get one llm lane per model, pushing the tool lane down.
 */
function laneOf(
  node: SpanNode,
  lanes: (string | null)[],
  multi: boolean,
): { className: string; top?: number } {
  if (node.kind === 'turn') return { className: 'top-[2px] h-[9px]' }
  if (node.kind === 'step') return { className: 'top-[13px] h-2' }
  if (node.kind === 'llm') {
    if (!multi) return { className: 'top-[23px] h-2' }
    return { className: 'h-2', top: 23 + LANE * lanes.indexOf(node.served_model ?? null) }
  }
  // Hooks sit thin on the tool lane, running right before and after the tool call they wrap.
  const thin = node.kind === 'hook'
  if (!multi) return { className: thin ? 'top-[35px] h-1' : 'top-[33px] h-2' }
  return { className: thin ? 'h-1' : 'h-2', top: 23 + LANE * lanes.length + (thin ? 2 : 0) }
}

const LEGEND = ['turn', 'step', 'llm', 'tool', 'hook'] as const

/**
 * Time minimap of the whole trace; clicking a bar selects that span.
 * The axis always spans the whole trace; there is no zoom.
 */
export function TraceMinimap({
  model,
  selected,
  onSelect,
  emphasis = null,
  bare = false,
  failed,
}: {
  model: TraceModel
  selected: string | null
  onSelect: (spanId: string) => void
  /** Spans of the highlighted serving model; other bars are dimmed */
  emphasis?: ReadonlySet<string> | null
  /** Draw only bars and legend, without border or header; the containing card draws the header */
  bare?: boolean
  /** Failed span count written at the end of the legend */
  failed?: number
}) {
  if (!(model.total > 0)) return null

  const multi = isMultiModelTrace(model)
  const lanes = llmLanes(model)
  const count = (match: (node: SpanNode) => boolean) => model.ordered.filter(match).length
  const cuts = count(isLengthCut)
  // Multi-model traces get one llm legend item per model; color is the only key to the lanes.
  const legend = LEGEND.flatMap((kind) =>
    kind === 'llm' && multi
      ? lanes.map((served) => ({
          key: `llm:${served}`,
          label: `llm ${served ?? UNRECORDED_LABEL}`,
          bar: modelBar(model.served, served),
          count: count((node) => node.kind === 'llm' && (node.served_model ?? null) === served),
        }))
      : [
          {
            key: kind,
            label: kind,
            bar: barClass(kind),
            count: count((node) => (kind === 'tool' ? isToolCall(node.kind) : node.kind === kind)),
          },
        ],
  )

  return (
    <div className={bare ? undefined : 'mb-3.5 overflow-hidden rounded-lg border'}>
      {!bare && (
        <div className="mb-2.5 flex flex-wrap items-baseline gap-2 border-b bg-muted/50 px-3 py-2 text-[13px]">
          <b>timeline</b>
          <span className="ml-auto font-mono text-muted-foreground tabular-nums">
            {seconds(model.total)} · {model.ordered.length} spans
          </span>
        </div>
      )}

      <div
        style={multi ? { height: 23 + LANE * lanes.length + 11 } : undefined}
        className={cn(
          'relative overflow-hidden',
          bare ? 'rounded bg-panel-3' : 'mx-3',
          !multi && 'h-[44px]',
        )}
      >
        {model.ordered
          .filter((node) => !isMessage(node))
          .map((node) => {
            const left = ((node.start - model.start) / model.total) * 100
            const width = Math.max(((node.end - node.start) / model.total) * 100, 0.25)
            const lane = laneOf(node, lanes, multi)
            return (
              <button
                key={node.span_id}
                type="button"
                onClick={() => onSelect(node.span_id)}
                title={`${spanLabel(node)} · ${seconds(node.end - node.start)}`}
                style={{
                  left: `${left.toFixed(3)}%`,
                  width: `${width.toFixed(3)}%`,
                  top: lane.top,
                }}
                className={cn(
                  'absolute rounded-sm',
                  lane.className,
                  node.ok === false
                    ? 'bg-crit'
                    : isLengthCut(node)
                      ? LENGTH_CUT_BAR
                      : spanBarClass(model, node),
                  emphasis !== null && !emphasis.has(node.span_id) && 'opacity-25',
                  node.span_id === selected &&
                    'outline-[1.5px] outline-offset-1 outline-foreground',
                )}
              />
            )
          })}
      </div>

      {bare && (
        <div className="mt-1 flex justify-between font-mono text-[10.5px] text-muted-foreground">
          <span>0s</span>
          <span>{seconds(model.total / 2)}</span>
          <span>{seconds(model.total)}</span>
        </div>
      )}
      <div
        className={cn(
          'flex flex-wrap gap-3 text-xs text-muted-foreground',
          bare ? 'mt-2' : 'mx-3 mt-1.5 mb-2.5',
        )}
      >
        {/* Steps and hooks exist only for some runs, so absent kinds are not listed. */}
        {legend
          .filter((item) =>
            item.key === 'hook' ? item.count > 0 : !bare || item.key !== 'step' || item.count > 0,
          )
          .map((item) => (
            <span key={item.key} className="inline-flex items-center gap-1">
              <i className={cn('inline-block size-2 rounded-md', item.bar)} />
              {item.label} {item.count}
            </span>
          ))}
        {failed !== undefined && (
          <span className="inline-flex items-center gap-1">
            <i className="inline-block size-2 rounded-md bg-crit" />
            failed {failed}
          </span>
        )}
        {cuts > 0 && (
          <Tooltip label={LENGTH_CUT_TIP}>
            <span tabIndex={0} className="inline-flex cursor-help items-center gap-1">
              <i className={cn('inline-block size-2 rounded-md', LENGTH_CUT_BAR)} />
              length {cuts}
            </span>
          </Tooltip>
        )}
      </div>
    </div>
  )
}
