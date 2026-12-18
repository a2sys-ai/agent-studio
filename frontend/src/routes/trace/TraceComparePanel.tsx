import { useCallback, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { useTrace, type ProblemResult, type SpanNode } from '@/api/queries/runs'
import { benchmarkSpanSource } from '@/api/queries/spanSource'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogTitle,
} from '@/components/Dialog'
import { CodePanel } from '@/components/ui/code-panel'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { Statistic, StatisticItem } from '@/components/ui/statistic'
import { StatusPill } from '@/components/ui/status-pill'
import { Tag } from '@/components/ui/tag'
import { cn } from '@/lib/utils'
import { gradedOf } from '@/routes/runs/format'
import { SCORE_STATUS_TONE } from '@/routes/runs/scoring'
import { DialogBody } from '@/routes/experiments/DialogBody'
import {
  bodyText,
  diffBodies,
  splitRows,
  addedMessages,
  type DiffLine,
} from '@/routes/trace/spanDiff'
import {
  COLLAPSE_OVER,
  seconds,
  traceModel,
  withWhole,
  type Outcome,
  type SectionKey,
  type TraceModel,
} from '@/routes/trace/format'
import { TraceNode, type NodeControls } from '@/routes/trace/TraceNode'
import { TraceTree, TraceTreeSkeleton } from '@/routes/trace/TraceTree'

/**
 * The trial shown on one side of the panel. The opening screen picks the Run and trial and the
 * labels for the header.
 */
export type TraceCompareSide = {
  runId: string
  runName: string | null
  trial: Outcome & Pick<ProblemResult, 'trial_name' | 'cost'>
  /** Short label for this side in the header and the Diff */
  tag?: string
  /** Draws the label in the accent color */
  highlighted?: boolean
  /** Name shown before the Run in the header */
  name?: string
}

type Stats = { duration: number; spans: number; input: number }

const NO_NODES: SpanNode[] = []

function statsOf(nodes: SpanNode[], model: TraceModel): Stats {
  return {
    duration: model.total,
    spans: nodes.length,
    input: nodes.reduce((carry, node) => carry + (node.usage?.input_tokens ?? 0), 0),
  }
}

function signed(value: number, format: (abs: number) => string) {
  return `${value > 0 ? '+' : value < 0 ? '−' : '±'}${format(Math.abs(value))}`
}

const RESULT_TONE = { resolved: 'good', stopped: 'muted', failed: 'crit' } as const

function kilo(value: number) {
  if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`
  return value >= 1000 ? `${(value / 1000).toFixed(1)}k` : String(Math.round(value))
}

function dollars(value: number) {
  return `$${value.toFixed(3)}`
}

/** The span opened first: the first failed span, else the first tool span, else the first span. */
function firstPickOf(model: TraceModel) {
  const list = model.ordered
  return (
    (list.find((node) => node.ok === false) ?? list.find((node) => node.kind === 'tool') ?? list[0])
      ?.span_id ?? null
  )
}

/** Reopening the panel keeps the last Diff layout. */
let lastView: 'split' | 'unified' = 'unified'

/**
 * Opens two trials of the same task side by side. Each trace is read once and each side picks its
 * own span. Inherited spans are left out, so only the spans each trial recorded are compared.
 */
export function TraceComparePanel({
  task,
  sides,
  onClose,
}: {
  task: string
  sides: [TraceCompareSide, TraceCompareSide]
  onClose: () => void
}) {
  const { t } = useTranslation()
  const left = useTrace(sides[0].runId, sides[0].trial.trial_name)
  const right = useTrace(sides[1].runId, sides[1].trial.trial_name)
  const traces = [left, right]
  // Bodies fetched in full from Original. The Diff and pair links use them too, as in TracePanel.
  const [fetched, setFetched] = useState<Record<string, SpanNode>>({})
  const onFetched = useCallback((whole: SpanNode) => {
    setFetched((prev) =>
      prev[whole.span_id] === whole ? prev : { ...prev, [whole.span_id]: whole },
    )
  }, [])
  const nodes = useMemo(
    () =>
      [left.data, right.data].map((data) =>
        data
          ? data.nodes.map((listed) =>
              fetched[listed.span_id] ? withWhole(listed, fetched[listed.span_id]) : listed,
            )
          : NO_NODES,
      ) as [SpanNode[], SpanNode[]],
    [left.data, right.data, fetched],
  )
  const models = useMemo(
    () => [traceModel(nodes[0]), traceModel(nodes[1])] as [TraceModel, TraceModel],
    [nodes],
  )
  const stats = traces.map((trace, index) =>
    trace.data ? statsOf(nodes[index], models[index]) : null,
  )
  // Picked spans are held by id and looked up in the latest response, so a refetched trace and the
  // Diff agree.
  const [chosenIds, setPickedIds] = useState<[string | null, string | null]>([null, null])
  const pickedIds = chosenIds.map((id, index) => id ?? firstPickOf(models[index])) as [
    string | null,
    string | null,
  ]
  const picked = pickedIds.map(
    (id, index) => nodes[index].find((node) => node.span_id === id) ?? null,
  ) as [SpanNode | null, SpanNode | null]
  const pick = (index: number, spanId: string) =>
    setPickedIds((now) => (index === 0 ? [spanId, now[1]] : [now[0], spanId]))

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] w-[min(86rem,calc(100vw-2rem))] flex-col gap-4 p-5">
        <div className="grid gap-1.5">
          <DialogTitle>
            {t('trace.comparePanel.title')}{' '}
            <span className="font-mono text-[13px] text-muted-foreground">{task}</span>
          </DialogTitle>
          <DialogDescription>{t('trace.comparePanel.description')}</DialogDescription>
        </div>

        <DialogBody
          className="auto-rows-max content-start"
          onSubmit={(event) => event.preventDefault()}
        >
          <div className="grid gap-3 lg:grid-cols-2">
            {sides.map((side, index) => (
              <SideHeader
                key={index}
                side={side}
                stats={stats[index]}
                base={index === 1 ? { stats: stats[0], cost: sides[0].trial.cost } : null}
              />
            ))}
          </div>

          <section className="grid gap-3 lg:grid-cols-2">
            {sides.map((_side, index) => {
              const trace = traces[index]
              return (
                <div key={index} className="min-w-0 rounded-lg border bg-card p-2">
                  <p className="px-2 pt-0.5 pb-1.5 text-xs text-muted-foreground">
                    {t(
                      index === 0 ? 'trace.comparePanel.pickLeft' : 'trace.comparePanel.pickRight',
                    )}
                  </p>
                  <div className="flex max-h-[240px] flex-col">
                    {trace.isPending ? (
                      <TraceTreeSkeleton />
                    ) : trace.error ? (
                      <Blank title={t('trace.comparePanel.loadFailed')}>
                        {trace.error.message}
                      </Blank>
                    ) : !trace.data?.nodes.length ? (
                      <Blank title={t('trace.comparePanel.noSpansTitle')}>
                        {t('trace.comparePanel.noSpans')}
                      </Blank>
                    ) : (
                      <SideTree
                        model={models[index]}
                        selected={pickedIds[index]}
                        onPick={(spanId) => pick(index, spanId)}
                      />
                    )}
                  </div>
                </div>
              )
            })}
          </section>

          <SpanDiff
            sides={sides}
            picked={picked}
            models={models}
            onFetched={onFetched}
            onPick={pick}
          />
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button>Close</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function SideHeader({
  side,
  stats,
  base,
}: {
  side: TraceCompareSide
  stats: Stats | null
  /** The left trial's values. Only the right side shows the difference */
  base: { stats: Stats | null; cost: number | null } | null
}) {
  const cost = side.trial.cost
  // Same wording as the problem screen: a continuous score shows the reward with a three-step tone
  // (`gradedOf`).
  const graded =
    side.trial.reward === null
      ? null
      : gradedOf(side.trial.reward, side.trial.resolved, side.trial.scoring)
  const cells: [string, React.ReactNode, string | null][] = [
    [
      'result',
      graded ? (
        <StatusPill tone={SCORE_STATUS_TONE[graded.tone]}>{graded.status}</StatusPill>
      ) : (
        <StatusPill tone={RESULT_TONE.stopped}>stopped</StatusPill>
      ),
      null,
    ],
    [
      'duration',
      stats ? seconds(stats.duration) : '—',
      stats && base?.stats ? signed(stats.duration - base.stats.duration, seconds) : null,
    ],
    [
      'span',
      stats ? stats.spans : '—',
      stats && base?.stats ? signed(stats.spans - base.stats.spans, String) : null,
    ],
    [
      'input token',
      stats ? kilo(stats.input) : '—',
      stats && base?.stats ? signed(stats.input - base.stats.input, kilo) : null,
    ],
    [
      'cost',
      cost === null ? '—' : dollars(cost),
      cost !== null && base && base.cost !== null ? signed(cost - base.cost, dollars) : null,
    ],
  ]

  return (
    <div className="grid gap-2">
      <div className="flex min-h-[22px] items-center gap-2">
        {side.tag && <Tag>{side.tag}</Tag>}
        {side.name && <b className="text-[13px] whitespace-nowrap">{side.name}</b>}
        <span
          className="min-w-0 truncate font-mono text-xs text-muted-foreground"
          title={side.runName ?? side.runId}
        >
          {side.runName ?? side.runId.slice(0, 8)}
        </span>
      </div>
      {/* Five cells on one row: at the default width (9rem), cost wraps in a half-width panel. */}
      <Statistic style={{ gridTemplateColumns: 'repeat(5, minmax(0, 1fr))' }}>
        {cells.map(([label, value, delta]) => (
          <StatisticItem key={label} label={label} value={value} sub={delta ?? '\u00a0'} />
        ))}
      </Statistic>
    </div>
  )
}

/** Initial expansion: every node for a small trace, only the roots for a large one. */
function firstOpen(model: TraceModel): ReadonlySet<string> {
  return model.ordered.length <= COLLAPSE_OVER
    ? new Set(model.children.keys())
    : new Set(model.roots.map((node) => node.span_id))
}

/** Mounts after the trace arrives, because the initial expansion comes from that trace. */
function SideTree({
  model,
  selected,
  onPick,
}: {
  model: TraceModel
  /** The panel holds the selection, because the pair links in Original change it too */
  selected: string | null
  onPick: (spanId: string) => void
}) {
  const [open, setOpen] = useState(() => firstOpen(model))

  const select = (spanId: string) => {
    if ((model.children.get(spanId) ?? []).length > 0) {
      setOpen((current) => {
        const next = new Set(current)
        if (next.has(spanId)) next.delete(spanId)
        else next.add(spanId)
        return next
      })
    }
    onPick(spanId)
  }

  return (
    <TraceTree
      model={model}
      open={open}
      keep={null}
      selected={selected}
      onSelect={select}
      outcomes
    />
  )
}

function SpanDiff({
  sides,
  picked,
  models,
  onPick,
  onFetched,
}: {
  sides: [TraceCompareSide, TraceCompareSide]
  picked: [SpanNode | null, SpanNode | null]
  /** Both trace models, to find a picked llm span's new messages and to link pairs in Original */
  models: [TraceModel, TraceModel]
  onPick: (index: number, spanId: string) => void
  /** Hands bodies fetched in full from Original up to the panel */
  onFetched: (whole: SpanNode) => void
}) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<'diff' | 'original'>('diff')
  const [view, setViewState] = useState(lastView)
  const setView = (next: 'split' | 'unified') => {
    lastView = next
    setViewState(next)
  }
  const [scope, setScope] = useState<'new' | 'full'>('new')
  const [before, after] = picked
  // If either side cannot find its new messages, both sides compare the whole input.
  const newMessages = useMemo(() => {
    if (!before || !after) return null
    const left = addedMessages(before, models[0])
    const right = addedMessages(after, models[1])
    return left && right ? ([left, right] as const) : null
  }, [before, after, models])
  const onlyNew = scope === 'new' && newMessages !== null
  const blocks = useMemo(
    () =>
      before && after
        ? (['input', 'output'] as const).map((key) => {
            const [left, right] =
              key === 'input' && onlyNew && newMessages ? newMessages : [before[key], after[key]]
            return {
              key,
              before: left,
              after: right,
              truncated: before[`${key}_truncated`] || after[`${key}_truncated`],
              note: key === 'input' && onlyNew ? t('trace.comparePanel.onlyNewNote') : null,
            }
          })
        : null,
    [before, after, newMessages, onlyNew, t],
  )
  // Only the visible blocks are diffed: large bodies have hundreds of line pairs, and diffing them
  // under the Original tab too freezes the page. Switching the layout does not diff again.
  const diffing = tab === 'diff'
  const inputLines = useMemo(
    () => (blocks && diffing ? diffBodies(blocks[0].before, blocks[0].after) : undefined),
    [blocks, diffing],
  )
  const outputLines = useMemo(
    () => (blocks && diffing ? diffBodies(blocks[1].before, blocks[1].after) : undefined),
    [blocks, diffing],
  )

  const bothLlm = before?.kind === 'llm' && after?.kind === 'llm'
  return (
    <section className="grid gap-3">
      <div className="grid gap-1.5">
        <span className="flex flex-wrap items-center gap-2">
          <Segmented
            size="sm"
            aria-label={t('trace.comparePanel.tabLabel')}
            value={tab}
            onValueChange={(value) => setTab(value as 'diff' | 'original')}
          >
            <SegmentedItem value="diff">Diff</SegmentedItem>
            <SegmentedItem value="original">Original</SegmentedItem>
          </Segmented>
          {tab === 'diff' && (
            <Segmented
              size="sm"
              aria-label={t('trace.comparePanel.layoutLabel')}
              value={view}
              onValueChange={(value) => setView(value as 'split' | 'unified')}
            >
              <SegmentedItem value="split">Split</SegmentedItem>
              <SegmentedItem value="unified">Unified</SegmentedItem>
            </Segmented>
          )}
          {bothLlm && (
            <Segmented
              size="sm"
              aria-label={t('trace.comparePanel.scopeLabel')}
              value={scope}
              onValueChange={(value) => setScope(value as 'new' | 'full')}
            >
              <SegmentedItem value="new">New</SegmentedItem>
              <SegmentedItem value="full">Full</SegmentedItem>
            </Segmented>
          )}
          <span className="max-w-[640px] text-xs text-muted-foreground">
            {tab === 'diff'
              ? t('trace.comparePanel.diffHelp')
              : t('trace.comparePanel.originalHelp')}
            {bothLlm && t('trace.comparePanel.scopeHelp')}
          </span>
        </span>
        {before && after && (
          <span className="text-xs text-muted-foreground">
            <b className="text-foreground">{sides[0].name}</b> {before.kind} · {before.name} ↔{' '}
            <b className="text-foreground">{sides[1].name}</b> {after.kind} · {after.name}
          </span>
        )}
      </div>

      {tab === 'original' ? (
        <div className="grid overflow-hidden rounded-lg border bg-card lg:grid-cols-2">
          {sides.map((side, index) => (
            <OriginalSide
              key={index}
              side={side}
              model={models[index]}
              node={picked[index]}
              onJump={(spanId) => onPick(index, spanId)}
              onFetched={onFetched}
            />
          ))}
        </div>
      ) : blocks ? (
        <div className={cn('grid gap-3', view === 'unified' && 'lg:grid-cols-2')}>
          {blocks.map((block) => (
            <DiffBlock
              key={block.key}
              label={block.key}
              before={block.before}
              after={block.after}
              lines={block.key === 'input' ? inputLines : outputLines}
              truncated={block.truncated}
              note={block.note}
              view={view}
            />
          ))}
        </div>
      ) : (
        <p className="py-6 text-center text-[13px] text-muted-foreground">
          {t('trace.comparePanel.pickBoth')}
        </p>
      )}
    </section>
  )
}

/** Shows the picked span as the trace screen does. Each side keeps its own folding. */
function OriginalSide({
  side,
  model,
  node,
  onJump,
  onFetched,
}: {
  side: TraceCompareSide
  /** Model built from spans with their fetched bodies, held by the panel */
  model: TraceModel
  node: SpanNode | null
  onJump: (spanId: string) => void
  onFetched: (whole: SpanNode) => void
}) {
  const { t } = useTranslation()
  const source = useMemo(
    () => benchmarkSpanSource(side.runId, side.trial.trial_name),
    [side.runId, side.trial.trial_name],
  )
  // Output is shown first, because input carries the whole earlier conversation and runs long.
  const [folded, setFolded] = useState<ReadonlySet<SectionKey>>(() => new Set(['input']))
  const controls: NodeControls = {
    folded,
    onFold: (key) =>
      setFolded((now) => {
        const next = new Set(now)
        if (next.has(key)) next.delete(key)
        else next.add(key)
        return next
      }),
    onJump,
  }

  return (
    <div className="min-w-0 px-3.5 py-2.5 odd:lg:border-r">
      {node ? (
        <TraceNode
          source={source}
          node={node}
          model={model}
          controls={controls}
          onFetched={onFetched}
        />
      ) : (
        <p className="py-6 text-center text-[13px] text-subtle">
          {t('trace.comparePanel.pickAbove')}
        </p>
      )}
    </div>
  )
}

const LINE = 'grid min-h-[1.5em] grid-cols-[16px_minmax(0,1fr)] gap-1 rounded-[2px] px-1'
const TONE = {
  same: '',
  removed: 'bg-[color-mix(in_oklch,var(--color-crit)_26%,transparent)]',
  added: 'bg-[color-mix(in_oklch,var(--color-good)_24%,transparent)]',
}
const MARK = { same: ' ', removed: '−', added: '+' }

/** Line diff of one input or output, drawn inside a dark CodePanel. */
function DiffBlock({
  label,
  before,
  after,
  lines,
  truncated,
  note,
  view,
}: {
  label: string
  before: unknown
  after: unknown
  /** null when the bodies differ too much to diff, undefined before diffing */
  lines: DiffLine[] | null | undefined
  truncated: boolean
  /** Note beside the name about what was compared */
  note: string | null
  view: 'split' | 'unified'
}) {
  const { t } = useTranslation()
  const cellOf = (line: DiffLine | null, index: number) =>
    line ? (
      <div key={index} className={cn(LINE, TONE[line.change])}>
        <span className="text-(--code-muted)">{MARK[line.change]}</span>
        <span>
          {line.words
            ? line.words.map((word, wordIndex) =>
                word.changed ? (
                  <b key={wordIndex} className="font-bold underline underline-offset-3">
                    {word.text}
                  </b>
                ) : (
                  word.text
                ),
              )
            : line.text}
        </span>
      </div>
    ) : (
      <div key={index} aria-hidden className={LINE} />
    )
  const same = lines?.every((line) => line.change === 'same') ?? false

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className="grid flex-1 *:h-full">
        <CodePanel
          title={`${label}${same ? t('trace.comparePanel.same') : ''}`}
          className="[overflow-wrap:anywhere] whitespace-pre-wrap"
        >
          {lines === undefined ? null : lines === null ? (
            <div className="grid grid-cols-2 gap-x-2 text-(--code-muted)">
              <span>{bodyText(before)}</span>
              <span>{bodyText(after)}</span>
            </div>
          ) : lines.length === 0 ? (
            <div className={LINE}>
              <span> </span>
              <span>{t('trace.comparePanel.empty')}</span>
            </div>
          ) : view === 'unified' ? (
            <div className="grid">{lines.map(cellOf)}</div>
          ) : (
            // Both cells of a row share one grid row, so a pair stays level even when a line wraps.
            <div className="grid grid-cols-2 gap-x-2">
              {splitRows(lines).flatMap((row, index) => [
                cellOf(row.left, index * 2),
                cellOf(row.right, index * 2 + 1),
              ])}
            </div>
          )}
        </CodePanel>
      </div>
      {(note || truncated || lines === null) && (
        <p className="text-xs text-muted-foreground">
          {note}
          {truncated && <span className="text-warn"> {t('trace.comparePanel.truncated')}</span>}
          {lines === null && (
            <span className="text-warn"> {t('trace.comparePanel.tooDifferent')}</span>
          )}
        </p>
      )}
    </div>
  )
}

function Blank({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="px-5 py-10 text-center text-[13px] leading-relaxed text-subtle">
      <b className="mb-1.5 block text-sm text-foreground">{title}</b>
      {children}
    </div>
  )
}
