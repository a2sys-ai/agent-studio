import { ChevronDown, ChevronRight, X } from 'lucide-react'
import { useMemo, useState, type ReactNode } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import type { Rollout, SpanStep } from '@/api/queries/rollouts'
import { useInheritedSpans, useRunProgress, useTrace, type SpanNode } from '@/api/queries/runs'
import { Button } from '@/components/ui/button'
import { CodePanel } from '@/components/ui/code-panel'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusPill } from '@/components/ui/status-pill'
import { cn } from '@/lib/utils'
import { forkResultOf, isLiveFork } from '@/routes/fork/lineage'
import { LABEL_RUN, LABEL_TRIAL } from '@/routes/fork/format'
import { FoldBox } from '@/routes/trace/FoldBox'
import { seconds, tokens } from '@/routes/trace/format'
import { SpanKindTag } from '@/routes/trace/SpanKindTag'
import {
  callMarks,
  commandOf,
  replyOf,
  resultOf,
  stepDuration,
  stepFailed,
  stepKey,
  stepsCost,
  stepsOf,
  type CallMark,
  type CompareStep,
} from '@/routes/trace/steps'
import { useRun } from '@/api/queries/runs'
import { isAccuracy } from '@/routes/runs/scoring'

/** One side of the comparison: the original trial or a fork. */
export type CompareSide = {
  name: string
  rollout: Rollout
  /** On the fork side, the step where it branched; appended messages attach to this step */
  forkedAt: SpanStep | null
}

/**
 * Spans of one side with inherited spans first; a fork's
 * trial name reaches its labels only after it ends.
 */
function useSideSpans(side: CompareSide) {
  const runId = side.rollout.labels[LABEL_RUN] ?? ''
  const live = isLiveFork(side.rollout)
  const forked = side.rollout.forked_from !== null
  const progress = useRunProgress(runId, live && !side.rollout.labels[LABEL_TRIAL])
  const trial = side.rollout.labels[LABEL_TRIAL] ?? progress.data?.trials[0]?.trial ?? ''
  const trace = useTrace(runId, trial, live)
  const inherited = useInheritedSpans(runId, trial, forked)
  const waiting = Boolean(trial) && (trace.isPending || (forked && inherited.isPending))
  const nodes = useMemo(
    () => [...(inherited.data ?? []), ...(trace.data?.nodes ?? [])],
    [inherited.data, trace.data],
  )
  return {
    runId,
    trial,
    live,
    nodes,
    waiting,
    // A trace already received keeps the comparison even if a refetch fails.
    error: (trace.data === undefined ? trace.error : null) ?? (forked ? inherited.error : null),
  }
}

export type ForkAt = { runId: string; trial: string; point: SpanStep }

/**
 * Side-by-side trace by step of the original and a fork, or a fork and its parent.
 * Steps before the branch point fold into one row; steps after it stay unpaired.
 */
export function ForkCompare({
  left,
  right,
  point,
  onFork,
}: {
  left: CompareSide
  right: CompareSide
  /** Branch point; before it both sides have the same record */
  point: SpanStep
  onFork?: (at: ForkAt) => void
}) {
  const { t } = useTranslation()
  const L = useSideSpans(left)
  const R = useSideSpans(right)
  const [open, setOpen] = useState<{ l: number | null; r: number | null }>({ l: null, r: null })

  if (L.waiting || R.waiting) return <Skeleton className="h-64" />
  // If one side's trace was not received, do not count its steps as 0.
  const failed = L.error ?? R.error
  if (failed)
    return (
      <p role="alert" className="text-[13px] text-crit">
        {t('trace.forkCompare.loadFailed', { message: failed.message })}
      </p>
    )

  const pointKey = stepKey(point)
  const leftSteps = stepsOf(L.nodes, left.forkedAt)
  const rightSteps = stepsOf(R.nodes, right.forkedAt)
  const before = leftSteps.filter((step) => step.key < pointKey)
  const leftPoint = leftSteps.find((step) => step.key === pointKey)
  const rightPoint = rightSteps.find((step) => step.key === pointKey)
  const leftAfter = leftSteps.filter((step) => step.key > pointKey)
  const rightAfter = rightSteps.filter((step) => step.key > pointKey)
  const calls = (steps: CompareStep[]) => steps.flatMap((step) => step.tools)
  const marks = new Map<SpanNode, CallMark>([
    ...callMarks(calls(leftAfter), calls(rightAfter)),
    ...callMarks(calls(rightAfter), calls(leftAfter)),
  ])

  const toggle = (side: 'l' | 'r', key: number) =>
    setOpen((now) => ({ ...now, [side]: now[side] === key ? null : key }))
  const togglePoint = (key: number) =>
    setOpen((now) => {
      const value = now.l === key && now.r === key ? null : key
      return { l: value, r: value }
    })

  const card = (step: CompareStep, side: 'l' | 'r' | null, isPoint = false) => {
    const data = side === 'l' ? L : R
    const expanded = side !== null && open[side] === step.key
    const label = isPoint
      ? t('trace.forkCompare.point')
      : step.tools.length
        ? t('trace.forkCompare.toolCalls', { count: step.tools.length })
        : step.llm?.ok === false
          ? t('trace.forkCompare.replyFailed')
          : step.llm?.ok === null && data.live
            ? t('trace.forkCompare.replyWaiting')
            : t('trace.forkCompare.replyOnly')
    const onClick =
      side === null
        ? undefined
        : isPoint
          ? () => togglePoint(step.key)
          : () => toggle(side, step.key)
    return (
      <div
        key={step.key}
        role={onClick ? 'button' : undefined}
        tabIndex={onClick ? 0 : undefined}
        aria-expanded={onClick ? expanded : undefined}
        onClick={onClick}
        onKeyDown={(event) => {
          if (onClick && event.key === 'Enter') onClick()
        }}
        className={cn(
          'min-w-0 rounded-lg border bg-card px-2 py-1.5',
          onClick && 'cursor-pointer hover:bg-panel-2',
          isPoint &&
            'border-primary/50 bg-[color-mix(in_oklch,var(--primary-weak)_55%,var(--card))]',
          expanded && 'shadow-[inset_0_0_0_2px_var(--primary)]',
          stepFailed(step) && 'border-crit/50',
          side === null && 'text-muted-foreground',
        )}
      >
        <div className="flex items-center gap-2 text-[12.5px]">
          <span className="font-mono text-[11.5px] font-bold text-muted-foreground">
            {step.point.step_id}
          </span>
          <SpanKindTag kind="llm" />
          <span className="text-[11.5px] text-muted-foreground">{label}</span>
          {isPoint && side === 'r' && step.message && (
            <b className="text-[11px] text-primary">{t('trace.forkCompare.addedMessage')}</b>
          )}
          {isPoint && side === 'r' && step.edited && (
            <b className="text-[11px] text-primary">{t('trace.forkCompare.editedCommand')}</b>
          )}
          <span className="ml-auto font-mono text-[11px] text-muted-foreground">
            {seconds(stepDuration(step))}
          </span>
          {side !== null &&
            (expanded ? (
              <ChevronDown aria-hidden className="size-3.5 text-muted-foreground" />
            ) : (
              <ChevronRight aria-hidden className="size-3.5 text-muted-foreground" />
            ))}
        </div>
        {step.tools.map((tool) => {
          const mark = marks.get(tool)
          return (
            <div
              key={tool.span_id}
              className="flex min-w-0 items-center gap-1.5 pt-[3px] pl-[30px] text-xs"
            >
              <SpanKindTag kind="tool" />
              <span
                className={cn(
                  'min-w-0 truncate',
                  (mark === 'uniq' || mark === 'diffout') && 'font-bold text-foreground',
                  mark === 'common' && 'text-muted-foreground',
                  tool.ok === false && 'text-crit',
                )}
              >
                {commandOf(tool)}
              </span>
              {mark === 'diffout' && <DiffOut />}
              {tool.ok === false && <X aria-hidden className="size-3 shrink-0 text-crit" />}
            </div>
          )
        })}
        {expanded && side !== null && (
          <StepBody
            step={step}
            fork={side === 'r'}
            live={data.live}
            canFork={Boolean(onFork && step.llm?.step && !step.inherited && !data.live)}
            onFork={() =>
              onFork &&
              step.llm?.step &&
              onFork({ runId: data.runId, trial: data.trial, point: step.llm.step })
            }
          />
        )}
      </div>
    )
  }

  const nTools = (steps: CompareStep[]) => steps.reduce((sum, step) => sum + step.tools.length, 0)
  const summary = (side: CompareSide, after: CompareStep[]) => (
    <>
      <span className="text-[11.5px] text-muted-foreground">{side.name}</span>
      <Result rollout={side.rollout} />
      <span className="text-[11.5px] text-muted-foreground">
        {t('trace.forkCompare.afterSummary', {
          steps: after.length,
          calls: nTools(after),
          cost: stepsCost(after).toFixed(3),
        })}
      </span>
    </>
  )
  const empty = (text: string) => <p className="text-xs text-muted-foreground italic">{text}</p>

  return (
    <div className="grid gap-4">
      <div className="mb-2.5 grid grid-cols-[1fr_auto_1fr] items-center gap-3 rounded-xl border bg-card px-3.5 py-2.5 shadow-xs max-[900px]:grid-cols-1">
        <div className="flex flex-wrap items-center gap-2 text-[13px]">
          {summary(left, leftAfter)}
        </div>
        <div className="text-center text-xs text-muted-foreground">
          {t('trace.forkCompare.pointStep', { step: point.step_id })}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2 text-[13px] max-[900px]:justify-start">
          {summary(right, rightAfter)}
        </div>
      </div>

      <div className="grid gap-1.5 p-2">
        <Columns>
          <div className="border-b-2 px-2 py-1 text-[13px]">
            <b className="font-semibold">{left.name}</b>
          </div>
          <div className="border-b-2 border-primary px-2 py-1 text-[13px]">
            <b className="font-semibold text-primary">{right.name}</b>
          </div>
        </Columns>
        {before.length > 0 && (
          <FoldBox
            plain
            className="mb-1.5"
            title={t('trace.forkCompare.sameRecord', {
              steps: point.step_id - 1 > 1 ? `1~${point.step_id - 1}` : '1',
            })}
            summary={t('trace.forkCompare.stepCount', { count: before.length })}
          >
            <Columns>
              <div className="flex min-w-0 flex-col gap-1.5">
                {before.map((step) => card(step, null))}
              </div>
              <div className="flex min-w-0 flex-col gap-1.5">
                {before.map((step) => card(step, null))}
              </div>
            </Columns>
          </FoldBox>
        )}
        <Columns>
          {leftPoint ? card(leftPoint, 'l', true) : empty(t('trace.forkCompare.noPointStep'))}
          {rightPoint ? card(rightPoint, 'r', true) : empty(t('trace.forkCompare.noPointStep'))}
        </Columns>
        <p className="px-2 pt-2 pb-1 text-[11.5px] font-semibold text-muted-foreground">
          {t('trace.forkCompare.unpairedNote', { step: point.step_id + 1 })}
        </p>
        <Columns>
          <div className="flex min-w-0 flex-col gap-1.5">
            {leftAfter.length
              ? leftAfter.map((step) => card(step, 'l'))
              : empty(t('trace.forkCompare.noAfterSteps'))}
          </div>
          <div className="flex min-w-0 flex-col gap-1.5">
            {rightAfter.length
              ? rightAfter.map((step) => card(step, 'r'))
              : empty(t('trace.forkCompare.noAfterSteps'))}
          </div>
        </Columns>
        <div className="flex flex-wrap gap-3.5 px-2 pt-2.5 pb-0.5 text-[11.5px] text-muted-foreground">
          <span>
            <Trans
              i18nKey="trace.forkCompare.legendUnique"
              components={{ b: <b className="text-foreground" /> }}
            />
          </span>
          <span>
            <Trans
              i18nKey="trace.forkCompare.legendCommon"
              components={{ dim: <span className="text-muted-foreground" /> }}
            />
          </span>
          <span className="inline-flex items-center gap-1">
            <DiffOut /> {t('trace.forkCompare.legendDiffOut')}
          </span>
          <span className="inline-flex items-center gap-1">
            <i className="inline-block size-2.5 rounded-xs border bg-primary-weak" />
            {t('trace.forkCompare.point')}
          </span>
          <span>{t('trace.forkCompare.cardHint')}</span>
        </div>
      </div>
    </div>
  )
}

function Columns({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <div className={cn('grid grid-cols-2 items-start gap-3 max-[900px]:grid-cols-1', className)}>
      {children}
    </div>
  )
}

function DiffOut() {
  const { t } = useTranslation()
  return (
    <span className="rounded-[4px] bg-warn-weak px-1.5 text-[10.5px] font-bold whitespace-nowrap text-warn">
      {t('trace.forkCompare.diffOut')}
    </span>
  )
}

/**
 * Result pill and reward; for continuous scores the pill is the reward.
 * Until the run's score settings load, only a placeholder shows instead of a pass-rate guess.
 */
function Result({ rollout }: { rollout: Rollout }) {
  const { data: run, isPending } = useRun(rollout.labels[LABEL_RUN] ?? '', { poll: false })
  if (isPending) return <Skeleton className="h-5 w-16" />
  const scoring = run?.scoring
  const status = forkResultOf(rollout, scoring)
  return (
    <>
      <StatusPill tone={status.tone}>{status.label}</StatusPill>
      {(!scoring || isAccuracy(scoring)) && (
        <span className="font-mono text-xs text-muted-foreground">
          {rollout.reward == null ? '–' : rollout.reward.toFixed(2)}
        </span>
      )}
    </>
  )
}

/** Bodies over 10 lines or 700 characters get a capped height with a show-all toggle. */
function Clamped({ text, code }: { text: string; code?: boolean }) {
  const { t } = useTranslation()
  const [full, setFull] = useState(false)
  const lines = text.split('\n').length
  const long = lines > 10 || text.length > 700
  return (
    <>
      <div className={cn(long && !full && 'max-h-[15em] overflow-hidden')}>
        {code ? (
          <CodePanel className="break-words whitespace-pre-wrap">{text}</CodePanel>
        ) : (
          <p className="text-[13px] leading-relaxed whitespace-pre-wrap">{text}</p>
        )}
      </div>
      {long && (
        <Button
          variant="link"
          size="xs"
          className="px-0"
          onClick={(event) => {
            event.stopPropagation()
            setFull(!full)
          }}
        >
          {full
            ? t('trace.forkCompare.collapse')
            : t('trace.forkCompare.showAll', { count: lines })}
        </Button>
      )}
    </>
  )
}

const SECTION = 'mt-2.5 mb-1 text-[11px] font-semibold tracking-[.04em] text-muted-foreground'

function StepBody({
  step,
  fork,
  live,
  canFork,
  onFork,
}: {
  step: CompareStep
  fork: boolean
  /** In a running trial, a reply with `ok: null` is shown as still waiting. */
  live: boolean
  canFork: boolean
  onFork: () => void
}) {
  const { t } = useTranslation()
  const usage = step.llm?.usage
  return (
    // Separate from the card toggle so clicking or selecting the body does not collapse the card.
    <div
      className="mt-2 cursor-default border-t pt-2"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      {(step.inherited || canFork) && (
        <div className="flex items-center justify-end gap-2">
          {step.inherited && (
            <span className="rounded-md bg-panel-3 px-1.5 text-xs text-muted-foreground">
              {t('trace.forkCompare.inherited')}
            </span>
          )}
          {canFork && (
            <Button size="xs" onClick={onFork}>
              {t('trace.forkCompare.forkHere')}
            </Button>
          )}
        </div>
      )}
      <p className={SECTION}>{t('trace.forkCompare.reply')}</p>
      {step.llm ? (
        step.llm.ok === false ? (
          <p className="text-[13px] text-crit">{step.llm.error ?? 'error'}</p>
        ) : step.llm.ok === null && live ? (
          <p className="text-xs text-muted-foreground">{t('trace.forkCompare.waitingReply')}</p>
        ) : (
          <Clamped text={replyOf(step.llm)} />
        )
      ) : (
        <p className="text-xs text-muted-foreground">{t('trace.forkCompare.noReply')}</p>
      )}
      {step.message && fork && (
        <>
          <p className={SECTION}>{t('trace.forkCompare.forkMessage')}</p>
          <p className="text-[13px] whitespace-pre-wrap">
            {typeof step.message.input === 'string'
              ? step.message.input
              : JSON.stringify(step.message.input)}
          </p>
        </>
      )}
      {step.tools.map((tool, index) => (
        <div key={tool.span_id}>
          <p className={SECTION}>
            {step.edited && fork
              ? t('trace.forkCompare.editedCommand')
              : t('trace.forkCompare.toolCall', { index: index + 1 })}{' '}
            · <span className="font-mono">{tool.name}</span>
            {tool.ok === false && (
              <span className="text-crit"> {t('trace.forkCompare.failed')}</span>
            )}
          </p>
          <Clamped text={`$ ${commandOf(tool)}\n${resultOf(tool)}`} code />
        </div>
      ))}
      <div className="mt-2.5 flex flex-wrap gap-3.5 text-xs text-muted-foreground">
        <span>
          {t('trace.forkCompare.time')}{' '}
          <b className="font-mono text-foreground">{seconds(stepDuration(step))}</b>
        </span>
        {usage && (
          <>
            <span>
              {t('trace.forkCompare.input')}{' '}
              <b className="font-mono text-foreground">{tokens(usage.input_tokens)}</b>
            </span>
            <span>
              {t('trace.forkCompare.output')}{' '}
              <b className="font-mono text-foreground">{tokens(usage.output_tokens)}</b>
            </span>
            <span>
              {t('trace.forkCompare.cost')}{' '}
              <b className="font-mono text-foreground">
                {usage.cost_usd == null ? '—' : `$${usage.cost_usd.toFixed(4)}`}
              </b>
            </span>
          </>
        )}
      </div>
    </div>
  )
}
