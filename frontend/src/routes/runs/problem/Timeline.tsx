import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import type { SpanNode } from '@/api/queries/runs'
import { cn } from '@/lib/utils'
import { hint, PanelBox } from '@/routes/runs/components/Section'
import { clock } from '@/routes/runs/problem/state'
import { isMessage, type TraceModel } from '@/routes/trace/format'

/** Each kind has its own lane, since turns span their children and overlapping would hide them. */
const LANE: Record<string, string> = {
  turn: 'top-[3px] h-2 bg-chart-4/50',
  llm: 'top-[15px] h-[11px] bg-chart-1',
  tool: 'top-[30px] h-[11px] bg-chart-2',
}
const OTHER_LANE = 'top-[30px] h-[11px] bg-subtle'
/**
 * step 이 있으면 Trace 미니맵처럼 turn 과 llm 사이에 step 줄을 둔다. step 이 llm, tool 을 시간으로
 * 감싸므로 tool 줄에 그리면 tool 이 묻힌다. 높이는 그대로 두고 줄을 얇게 나눈다.
 */
const STEP_LANE: Record<string, string> = {
  turn: 'top-[3px] h-[6px] bg-chart-4/50',
  step: 'top-[12px] h-[6px] bg-warn',
  llm: 'top-[21px] h-[9px] bg-chart-1',
  tool: 'top-[33px] h-[9px] bg-chart-2',
}
const STEP_OTHER_LANE = 'top-[33px] h-[9px] bg-subtle'

const LEGEND = [
  ['turn', 'bg-chart-4/50'],
  ['step', 'bg-warn'],
  ['llm', 'bg-chart-1'],
  ['tool', 'bg-chart-2'],
  ['failed', 'bg-crit'],
] as const

/**
 * Timeline of one trial; clicking a bar opens that span in the Trace tab (`span` URL param).
 * The line beside it says in one sentence how the trial ended.
 */
export function Timeline({
  model,
  ending,
  traceTo,
}: {
  model: TraceModel
  ending: string
  traceTo: (spanId: string) => string
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const count = (kind: string) => model.ordered.filter((node) => node.kind === kind).length
  const total = model.total
  const at = (value: number) => ((value / total) * 100).toFixed(2)
  const steps = count('step') > 0
  const lane = steps ? STEP_LANE : LANE
  const otherLane = steps ? STEP_OTHER_LANE : OTHER_LANE

  return (
    <PanelBox
      title="Timeline"
      aside={`${count('turn')} turns · ${count('llm')} llm · ${count('tool')} tool · ${clock(total)}`}
    >
      <div
        role="group"
        aria-label={t('runs.timeline.axisLabel')}
        className="relative h-[46px] overflow-hidden rounded bg-panel-3"
      >
        {model.ordered
          .filter((node) => !isMessage(node))
          .map((node: SpanNode) => (
            <button
              key={node.span_id}
              type="button"
              title={`${node.kind} · ${node.name} · ${clock(node.end - node.start)}`}
              aria-label={`${node.kind} ${node.name}`}
              onClick={() => void navigate(traceTo(node.span_id))}
              style={{
                left: `${at(node.start - model.start)}%`,
                width: `${Math.max(0.4, ((node.end - node.start) / total) * 100).toFixed(2)}%`,
              }}
              className={cn(
                'absolute min-w-0.5 cursor-pointer rounded-[2px] hover:brightness-85',
                lane[node.kind] ?? otherLane,
                node.ok === false && 'bg-crit',
              )}
            />
          ))}
      </div>
      <div className="mt-1 flex justify-between font-mono text-[10.5px] text-muted-foreground">
        <span>0s</span>
        <span>{clock(total / 2)}</span>
        <span>{clock(total)}</span>
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-3 text-[11.5px] text-muted-foreground">
          {LEGEND.filter(([label]) => label !== 'step' || steps).map(([label, color]) => (
            <span key={label} className="inline-flex items-center gap-1.5">
              <i className={cn('inline-block size-[9px] rounded-[2px]', color)} />
              {label}
            </span>
          ))}
        </div>
        <span className={hint}>
          {ending} {t('runs.timeline.clickHint')}
        </span>
      </div>
    </PanelBox>
  )
}
