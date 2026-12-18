import { ArrowDownIcon, ArrowUpIcon, ChevronRight } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import type { SpanStep } from '@/api/queries/rollouts'
import type { SpanSource } from '@/api/queries/spanSource'
import type { SpanNode } from '@/api/queries/runs'
import { RouterTextLink } from '@/components/RouterTextLink'
import { Tooltip } from '@/components/Tooltip'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { CodePanel } from '@/components/ui/code-panel'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Statistic, StatisticItem } from '@/components/ui/statistic'
import { StatusPill } from '@/components/ui/status-pill'
import { Tag } from '@/components/ui/tag'
import { cn } from '@/lib/utils'
import { kindLabelOf } from '@/routes/fork/format'
import { hitRate, percent } from '@/routes/runs/format'
import { HookDetail, ToolsSent } from '@/routes/trace/CallDetail'
import {
  COLLAPSE_OVER,
  failedAncestry,
  failedCount,
  isCounted,
  isLengthCut,
  isMultiModelTrace,
  LENGTH_CUT_TIP,
  modelAncestry,
  placeInherited,
  seconds,
  spanDuration,
  tokens,
  traceModel,
  turnOf,
  usd,
  withWhole,
  type SectionKey,
  type TraceModel,
} from '@/routes/trace/format'
import { SpanKindTag } from '@/routes/trace/SpanKindTag'
import { TraceMinimap } from '@/routes/trace/TraceMinimap'
import { SpanBody, type NodeControls } from '@/routes/trace/TraceNode'
import { useSpanNotes } from '@/routes/trace/spanNotes'
import { TraceTree } from '@/routes/trace/TraceTree'
import { TimeBreakdown, TurnTable } from '@/routes/trace/TurnTime'
import { callsOf, metricRows, sortTurns, type TurnSort } from '@/routes/trace/turnMetrics'

type KindFilter = 'all' | 'llm' | 'tool' | 'failed'

/**
 * Left list: Tree is the span tree, Metrics is a table
 * with one row per step (per turn without steps)
 */
type ListView = 'tree' | 'metrics'

/** The node itself or the nearest enclosing span that is a Metrics row. */
function enclosing(model: TraceModel, node: SpanNode, rows: ReadonlySet<string>) {
  let current: SpanNode | undefined = node
  while (current) {
    if (rows.has(current.span_id)) return current
    current = current.parent_span_id ? model.byId.get(current.parent_span_id) : undefined
  }
  return null
}

/**
 * Problem whose calls and tools all succeeded but
 * tests failed: failed test count and Overview address
 */
export type TestsFailed = { count: number; overviewTo: string }

type ForkEdit = NonNullable<SpanNode['fork_edits']>[number]

/** Address of the fork that made that edit at that step; null when the fork cannot be identified */
export type ForkLinkOf = (step: SpanStep, edit: ForkEdit) => string | null

/** "All models" in the serving model filter; Select does not accept an empty value. */
const ALL_MODELS = '__all__'

/**
 * Trace view for experiment problems and forks: timeline strip, span tree and span detail.
 * The Workflows run screen uses `TracePanel`.
 */
export function TraceExplorer({
  source,
  nodes: listed,
  live,
  onFork,
  forkLinkOf,
  counted,
  picked,
  testsFailed = null,
  children,
}: {
  source: SpanSource
  nodes: SpanNode[]
  live: boolean
  /** Fork from that step; without it there is no entry point */
  onFork?: (step: SpanStep) => void
  /**
   * Address of the fork that made an edit, linked from the edit block; without it there is no link
   */
  forkLinkOf?: ForkLinkOf
  /**
   * Spans the strip counts before the list renders,
   * given by a fork trial waiting for inherited spans
   */
  counted?: SpanNode[]
  /**
   * Span the URL points to: selected with its ancestors
   * expanded when in the tree, followed when it changes
   */
  picked?: string | null
  /**
   * For problems that failed in tests, the count and
   * Overview address; shown on top only without failed spans
   */
  testsFailed?: TestsFailed | null
  /** Loading, empty or error state drawn when there are no spans */
  children?: ReactNode
}) {
  // Spans fetched in full; the model must be built from these
  // bodies so pair links and continuation use the full text.
  const [fetched, setFetched] = useState<Record<string, SpanNode>>({})
  const onFetched = useCallback((node: SpanNode) => {
    setFetched((prev) => (prev[node.span_id] === node ? prev : { ...prev, [node.span_id]: node }))
  }, [])
  const nodes = useMemo(
    () =>
      placeInherited(
        listed.map((node) => {
          const whole = fetched[node.span_id]
          return whole ? withWhole(node, whole) : node
        }),
      ),
    [listed, fetched],
  )
  // Totals use only spans this trial wrote, leaving out
  // inherited spans and those repeating the branch point.
  const own = useMemo(() => (counted ?? nodes).filter(isCounted), [counted, nodes])
  // While running, order by arrival so new calls append at the bottom; afterwards order by start.
  const model = useMemo(() => traceModel(nodes, live ? 'end' : 'start'), [nodes, live])

  if (nodes.length === 0) {
    return (
      <div className="grid gap-4">
        {own.length > 0 && <Strip nodes={own} live={live} />}
        {children && <div className="rounded-lg border bg-card">{children}</div>}
      </div>
    )
  }
  return (
    <Explorer
      source={source}
      model={model}
      own={own}
      live={live}
      onFetched={onFetched}
      onFork={onFork}
      forkLinkOf={forkLinkOf}
      picked={picked}
      testsFailed={testsFailed}
    />
  )
}

/** Timeline strip, collapsed at first; its header sums the spans this trial wrote itself. */
function Strip({
  nodes,
  live,
  children,
}: {
  nodes: SpanNode[]
  live: boolean
  children?: ReactNode
}) {
  const { t } = useTranslation()
  const sum = (pick: (node: SpanNode) => number | null | undefined) =>
    nodes.reduce((carry, node) => carry + (pick(node) ?? 0), 0)
  // The denominator is input, which includes cache reads, so the ratio never exceeds 1.
  const input = sum((node) => node.usage?.input_tokens)
  // With no span carrying a cost, the cost is unknown rather than 0.
  const cost = nodes.some((node) => node.usage?.cost_usd != null)
    ? sum((node) => node.usage?.cost_usd)
    : null
  const total = nodes.length
    ? Math.max(...nodes.map((node) => node.end)) - Math.min(...nodes.map((node) => node.start))
    : 0
  const [open, setOpen] = useState(false)
  const shown = open && children
  return (
    <section
      aria-label={t('trace.explorer.totals')}
      className="min-w-0 overflow-hidden rounded-lg border bg-card"
    >
      <div
        className={cn(
          'flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5',
          shown && 'border-b',
        )}
      >
        <span className="flex items-center gap-2">
          {children ? (
            <button
              type="button"
              aria-expanded={open}
              onClick={() => setOpen(!open)}
              className="flex items-center gap-1.5 rounded-[4px] outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
            >
              <ChevronRight
                aria-hidden
                className={cn(
                  'size-3.5 text-muted-foreground transition-transform',
                  open && 'rotate-90',
                )}
              />
              <b className="text-[13px]">Timeline</b>
            </button>
          ) : (
            <b className="text-[13px]">Timeline</b>
          )}
          {live && <StatusPill tone="primary">{t('trace.explorer.live')}</StatusPill>}
        </span>
        <span className="font-mono text-xs text-muted-foreground tabular-nums">
          {seconds(total)} · {nodes.length} spans · in {tokens(input)} · out{' '}
          {tokens(sum((node) => node.usage?.output_tokens))} · cache{' '}
          {percent(
            hitRate(
              sum((node) => node.usage?.cached_tokens),
              input,
            ),
          )}{' '}
          · {usd(cost)}
        </span>
      </div>
      {shown && <div className="p-4">{children}</div>}
    </section>
  )
}

/** Set including ancestors, so kind filters keep the tree hierarchy. */
function ancestryOf(model: TraceModel, match: (node: SpanNode) => boolean) {
  const keep = new Set<string>()
  for (const node of model.byId.values()) {
    if (!match(node)) continue
    let current: SpanNode | undefined = node
    while (current && !keep.has(current.span_id)) {
      keep.add(current.span_id)
      current = current.parent_span_id ? model.byId.get(current.parent_span_id) : undefined
    }
  }
  return keep
}

/** Expand the root and its steps; expanding only the root fills the first view with step rows. */
function firstOpen(model: TraceModel) {
  return new Set(
    model.roots.flatMap((node) => [
      node.span_id,
      ...(model.children.get(node.span_id) ?? [])
        .filter((child) => child.kind === 'step')
        .map((child) => child.span_id),
    ]),
  )
}

/** First span to select: a failed span if any, otherwise the first root. */
function firstPick(model: TraceModel) {
  return (
    model.ordered.find((node) => node.ok === false && !node.inherited_from)?.span_id ??
    model.roots[0]?.span_id ??
    null
  )
}

function Explorer({
  source,
  model,
  own,
  live,
  onFetched,
  onFork,
  forkLinkOf,
  picked,
  testsFailed,
}: {
  source: SpanSource
  model: TraceModel
  own: SpanNode[]
  live: boolean
  onFetched: (node: SpanNode) => void
  onFork?: (step: SpanStep) => void
  forkLinkOf?: ForkLinkOf
  picked?: string | null
  testsFailed?: TestsFailed | null
}) {
  const { t } = useTranslation()
  // Over 40 spans, open collapsed, expanding turns with the selected span or a failure.
  const [open, setOpen] = useState<ReadonlySet<string>>(() => {
    if (model.ordered.length <= COLLAPSE_OVER) return firstOpen(model)
    const picked = firstPick(model)
    const keep = picked ? ancestryOf(model, (node) => node.span_id === picked) : new Set<string>()
    for (const id of failedAncestry(model)) keep.add(id)
    return new Set([...keep].filter((id) => (model.children.get(id) ?? []).length > 0))
  })
  const [selected, setSelected] = useState<string | null>(() => firstPick(model))
  const [filter, setFilter] = useState<KindFilter>('all')
  const [served, setServed] = useState<string | null>(null)
  const [folded, setFolded] = useState<ReadonlySet<SectionKey>>(new Set())
  const [view, setView] = useState<ListView>('tree')
  const [turnSort, setTurnSort] = useState<TurnSort>({ key: 'turn', dir: 1 })
  const metrics = useMemo(
    () => (view === 'metrics' ? metricRows(model) : { unit: 'turn' as const, rows: [], turns: [] }),
    [view, model],
  )
  const rows = metrics.rows

  const failed = failedCount(model.ordered)
  const multi = isMultiModelTrace(model)
  const shownModel = multi && served !== null && model.served.includes(served) ? served : null
  const emphasis = shownModel !== null ? modelAncestry(model, shownModel) : null
  const keep =
    filter === 'all'
      ? null
      : filter === 'failed'
        ? failedAncestry(model)
        : ancestryOf(model, (node) => node.kind === filter)
  const current =
    selected !== null && model.byId.has(selected) ? selected : (model.roots[0]?.span_id ?? null)
  const node = current ? model.byId.get(current) : undefined
  // Row selected in Metrics: the step or turn enclosing the selected span.
  const rowIds = useMemo(() => new Set(rows.map((row) => row.turn.span_id)), [rows])
  const pickedRow = node ? enclosing(model, node, rowIds) : null
  const turns = model.ordered.filter((one) => one.kind === 'turn').length
  const turnNames = useMemo(() => {
    // Subagent turns are not counted; the turn is named only when there are two or more root turns.
    if (metrics.unit !== 'step' || metrics.turns.length < 2) return undefined
    const labels = new Map(
      metrics.turns.map((row, index) => [row.turn.span_id, row.turn.name || `turn ${index + 1}`]),
    )
    return new Map(
      metrics.rows
        .filter((row) => row.turn.kind === 'step')
        .map((row) => [row.turn.span_id, labels.get(turnOf(model, row.turn)?.span_id ?? '') ?? '']),
    )
  }, [metrics, model])
  const parents = [...model.children.keys()].filter((id) => model.byId.has(id))
  const foldedRoots = model.roots.filter(
    (root) => (model.children.get(root.span_id) ?? []).length > 0 && !open.has(root.span_id),
  ).length

  // Expand the ancestors of a span selected inside a collapsed
  // branch, so picks from the strip or links stay visible.
  const pick = useCallback(
    (spanId: string) => {
      setSelected(spanId)
      setOpen((now) => {
        const next = new Set(now)
        let parent = model.byId.get(spanId)?.parent_span_id
        while (parent) {
          next.add(parent)
          parent = model.byId.get(parent)?.parent_span_id
        }
        return next.size === now.size ? now : next
      })
    },
    [model],
  )

  // Select the URL's span once it is in the tree, following
  // each value only once so user picks are not undone.
  const followed = useRef<string | null>(null)
  useEffect(() => {
    if (!picked) {
      followed.current = null
      return
    }
    if (picked === followed.current || !model.byId.has(picked)) return
    followed.current = picked
    pick(picked)
  }, [picked, model, pick])

  // Clicking a tree row selects it and toggles it when it has children.
  const toggle = (spanId: string) => {
    if ((model.children.get(spanId) ?? []).length > 0) {
      setOpen((now) => {
        const next = new Set(now)
        if (next.has(spanId)) next.delete(spanId)
        else next.add(spanId)
        return next
      })
    }
    setSelected(spanId)
  }

  // Metrics has no span rows, so selection moves through rows in table order.
  const step = useCallback(
    (by: number) => {
      const ids =
        view === 'metrics'
          ? sortTurns(rows, turnSort).map((row) => row.turn.span_id)
          : model.ordered.map((one) => one.span_id)
      const here = view === 'metrics' ? pickedRow?.span_id : current
      const at = ids.findIndex((id) => id === here)
      const target = ids[Math.max(0, Math.min(ids.length - 1, at + by))]
      if (target) pick(target)
    },
    [view, rows, turnSort, pickedRow, model, current, pick],
  )

  // ↑↓ move the selection, except inside inputs and dialogs.
  // Hidden panels (other problem tabs) ignore keys so that tab can still scroll.
  const root = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
      if (root.current?.closest('[hidden]')) return
      const target = event.target as HTMLElement | null
      if (target?.closest('input, textarea, select, [role=dialog], [role=listbox]')) return
      event.preventDefault()
      step(event.key === 'ArrowDown' ? 1 : -1)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [step])

  const changeFilter = (next: KindFilter) => {
    // Expand everything while filtering, so filtered matches are not hidden in collapsed branches.
    if (next !== 'all') setOpen(new Set(model.children.keys()))
    setFilter(next)
  }

  const controls: NodeControls = {
    folded,
    onFold: (key) =>
      setFolded((now) => {
        const next = new Set(now)
        if (next.has(key)) next.delete(key)
        else next.add(key)
        return next
      }),
    onJump: pick,
    experiments: true,
  }

  const viewSwitch = (
    <Segmented
      size="sm"
      aria-label={t('trace.explorer.viewLabel')}
      value={view}
      onValueChange={(value) => setView(value as ListView)}
    >
      <SegmentedItem value="tree">Tree</SegmentedItem>
      <SegmentedItem value="metrics">Metrics</SegmentedItem>
    </Segmented>
  )

  return (
    <div ref={root} className="grid gap-4">
      {testsFailed && failed === 0 && (
        <Alert tone="info">
          <AlertDescription>
            <Trans
              i18nKey="trace.explorer.testsFailed"
              count={testsFailed.count}
              components={{ overview: <RouterTextLink to={testsFailed.overviewTo} /> }}
            />
          </AlertDescription>
        </Alert>
      )}
      {own.length > 0 && (
        <Strip nodes={own} live={live}>
          <TraceMinimap
            bare
            model={model}
            selected={current}
            onSelect={pick}
            emphasis={emphasis}
            failed={failed}
          />
        </Strip>
      )}
      <div
        className={cn(
          'grid items-start gap-4 max-[1060px]:grid-cols-1',
          view === 'metrics'
            ? 'grid-cols-[minmax(0,3fr)_minmax(320px,2fr)]'
            : 'grid-cols-[minmax(280px,2fr)_minmax(0,3fr)]',
        )}
      >
        {view === 'metrics' ? (
          <section className="min-w-0 self-start rounded-lg border bg-card p-2">
            <div className="flex flex-wrap items-center justify-between gap-2 px-1.5 pt-0.5 pb-2">
              {viewSwitch}
              <span className="text-xs text-muted-foreground">
                {rows.length} {metrics.unit}
                {rows.length === 1 ? '' : 's'}
              </span>
            </div>
            <TurnTable
              rows={rows}
              unit={metrics.unit}
              turnNames={turnNames}
              totals={metrics.turns}
              selected={pickedRow?.span_id ?? null}
              onSelect={pick}
              sort={turnSort}
              onSort={setTurnSort}
              live={live}
            />
          </section>
        ) : (
          <section className="min-w-0 self-start rounded-lg border bg-card p-2">
            <div className="flex flex-wrap items-center justify-between gap-2 px-1.5 pt-0.5 pb-1.5">
              {viewSwitch}
              <Segmented
                size="sm"
                aria-label="Span filter"
                value={filter}
                onValueChange={(value) => changeFilter(value as KindFilter)}
              >
                <SegmentedItem value="all">All</SegmentedItem>
                <SegmentedItem value="llm">llm</SegmentedItem>
                <SegmentedItem value="tool">tool</SegmentedItem>
                <SegmentedItem
                  value="failed"
                  disabled={failed === 0}
                  title={failed === 0 ? t('trace.explorer.noFailedSpans') : undefined}
                >
                  failed{failed > 0 && ` (${failed})`}
                </SegmentedItem>
              </Segmented>
            </div>
            <div className="flex flex-wrap items-center gap-1 px-1.5 pb-2">
              <Button variant="ghost" size="xs" onClick={() => setOpen(new Set())}>
                Collapse all
              </Button>
              <Button variant="ghost" size="xs" onClick={() => setOpen(new Set(parents))}>
                Expand all
              </Button>
              {multi && (
                <label className="ml-auto flex items-center gap-1 text-xs text-muted-foreground">
                  {t('trace.explorer.model')}
                  <Select
                    value={shownModel ?? ALL_MODELS}
                    onValueChange={(value) => setServed(value === ALL_MODELS ? null : value)}
                  >
                    <SelectTrigger
                      size="sm"
                      aria-label={t('trace.explorer.servedModel')}
                      className="w-auto font-mono"
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={ALL_MODELS}>all models</SelectItem>
                      {model.served.map((name) => (
                        <SelectItem key={name} value={name}>
                          {name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </label>
              )}
              <span className="ml-auto text-xs text-muted-foreground">
                {model.ordered.length} spans · {turns} {turns === 1 ? 'turn' : 'turns'}
                {foldedRoots ? ` · ${t('trace.explorer.folded', { count: foldedRoots })}` : ''}
              </span>
            </div>
            <div className="flex min-h-0 flex-col">
              <TraceTree
                model={model}
                open={open}
                keep={keep}
                emphasis={emphasis}
                selected={current}
                onSelect={toggle}
                live={live}
                bars={false}
                emptyHint={t('trace.explorer.noMatch')}
                turnCounts
              />
            </div>
            <p className="px-1.5 pt-2 pb-0.5 text-xs text-muted-foreground">
              {t('trace.explorer.treeHint')}
            </p>
          </section>
        )}

        {node && (
          <Detail
            source={source}
            node={node}
            model={model}
            live={live}
            controls={controls}
            onFetched={onFetched}
            onFork={onFork}
            forkLinkOf={forkLinkOf}
            onStep={step}
            onPick={pick}
          />
        )}
      </div>
    </div>
  )
}

function cacheShare(cached: number | null, input: number | null) {
  const rate = hitRate(cached, input)
  return rate === null ? '—' : `${Math.round(rate * 100)}%`
}

function Detail({
  source,
  node,
  model,
  live,
  controls,
  onFetched,
  onFork,
  forkLinkOf,
  onStep,
  onPick,
}: {
  source: SpanSource
  node: SpanNode
  model: TraceModel
  live: boolean
  controls: NodeControls
  onFetched: (node: SpanNode) => void
  onFork?: (step: SpanStep) => void
  forkLinkOf?: ForkLinkOf
  onStep: (by: number) => void
  onPick: (spanId: string) => void
}) {
  const { t } = useTranslation()
  const notes = useSpanNotes()
  const at = model.ordered.findIndex((one) => one.span_id === node.span_id)
  const usage = node.usage
  const calls = node.kind === 'turn' ? callsOf(model, node) : []
  const forkable = onFork && node.kind === 'llm' && node.step && !node.inherited_from

  return (
    <section className="min-w-0 overflow-hidden rounded-lg border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3">
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <SpanKindTag kind={node.kind} />
          <b className="font-mono text-[13px]">{node.name || node.span_id.slice(0, 8)}</b>
          {/* Separate from call success (ok); a truncated call still got a response. */}
          {isLengthCut(node) && (
            <Tooltip label={LENGTH_CUT_TIP}>
              <Tag tabIndex={0} color="amber" className="cursor-help">
                length
              </Tag>
            </Tooltip>
          )}
          {model.repeated.has(node.span_id) && <Tag>↻ same args as the previous call</Tag>}
          {node.inherited_from && (
            <Tag title={t('trace.explorer.inheritedTitle', { trial: node.inherited_from.trial })}>
              {t('trace.explorer.inherited')}
            </Tag>
          )}
          {node.fork_point && (
            <Tag color="violet" title={t('trace.explorer.forkPointTitle')}>
              {t('trace.explorer.forkPoint')}
            </Tag>
          )}
          {node.fork_edits && <Tag color="amber">{t('trace.explorer.forkEdited')}</Tag>}
          {forkable && (
            <Button size="xs" onClick={() => node.step && onFork(node.step)}>
              {t('trace.explorer.forkHere')}
            </Button>
          )}
        </span>
        <span className="flex items-center gap-1">
          {/* A null `ok` is unknown, so it is not written as a failure. */}
          {node.ok !== null && (
            <StatusPill tone={node.ok ? 'good' : 'crit'}>{node.ok ? 'ok' : 'failed'}</StatusPill>
          )}
          <Button
            variant="secondary"
            size="icon-xs"
            aria-label={t('trace.explorer.prevSpan')}
            title={t('trace.explorer.prevSpan')}
            disabled={at <= 0}
            onClick={() => onStep(-1)}
          >
            <ArrowUpIcon aria-hidden />
          </Button>
          <Button
            variant="secondary"
            size="icon-xs"
            aria-label={t('trace.explorer.nextSpan')}
            title={t('trace.explorer.nextSpan')}
            disabled={at >= model.ordered.length - 1}
            onClick={() => onStep(1)}
          >
            <ArrowDownIcon aria-hidden />
          </Button>
        </span>
      </div>

      <div className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-3 p-4">
        {/* Start and Cache read are helper lines; six cells would wrap the llm metrics 4+2. */}
        <Statistic>
          <StatisticItem
            label="Duration"
            value={
              node.ok === null && live ? (
                <span className="font-sans">{t('trace.explorer.inProgress')}</span>
              ) : (
                spanDuration(node)
              )
            }
            sub={`start +${seconds(node.start - model.start)}`}
          />
          {usage && (
            <>
              <StatisticItem
                label="Input tokens"
                value={tokens(usage.input_tokens)}
                // Keep the ratio an integer so it fits the narrow cell.
                sub={`cache read ${tokens(usage.cached_tokens)} (${cacheShare(usage.cached_tokens, usage.input_tokens)})`}
              />
              <StatisticItem label="Output tokens" value={tokens(usage.output_tokens)} />
              <StatisticItem label="Cost" value={usd(usage.cost_usd)} />
            </>
          )}
          {node.kind === 'tool' && (
            <>
              <StatisticItem label="Tool" value={node.name} />
              <StatisticItem label="tool_call_id" value={node.tool_call_id ?? '—'} />
            </>
          )}
          {node.kind === 'llm' && isMultiModelTrace(model) && (
            <StatisticItem label="Model" value={node.served_model ?? '—'} />
          )}
          {node.kind === 'turn' && (
            <>
              {/* Includes calls through steps and subagents, matching the Metrics count. */}
              <StatisticItem
                label="llm calls"
                value={calls.filter((one) => one.kind === 'llm').length}
              />
              <StatisticItem
                label="tool calls"
                value={calls.filter((one) => one.kind === 'tool').length}
              />
            </>
          )}
        </Statistic>

        {node.kind === 'llm' && (
          <>
            <ToolsSent node={node} />
          </>
        )}

        {/* A span ended by interruption has an unknown result, so it is dimmed. */}
        {node.error !== null && (
          <div data-section="error">
            <Alert tone={node.ok === null ? 'info' : 'crit'}>
              <AlertDescription className="whitespace-pre-wrap">{node.error}</AlertDescription>
            </Alert>
          </div>
        )}

        {notes?.detail(node)}

        {node.fork_edits && (
          <ForkEdits
            edits={node.fork_edits}
            linkOf={forkLinkOf && node.step ? (edit) => forkLinkOf(node.step!, edit) : undefined}
          />
        )}

        {/* Hook spans have no body, only attrs. */}
        {node.kind === 'hook' ? (
          <HookDetail node={node} model={model} onJump={controls.onJump} />
        ) : (
          <div>
            <SpanBody
              source={source}
              node={node}
              model={model}
              controls={controls}
              onFetched={onFetched}
            />
          </div>
        )}

        {(node.kind === 'turn' || node.kind === 'step') && (
          <TimeBreakdown model={model} turn={node} live={live} onSelect={onPick} />
        )}
      </div>
    </section>
  )
}

/**
 * Edits that forks from this point made to this span. This span is the original record,
 * and the edited step has no span in the fork's inherited record, so edits show only here.
 */
function ForkEdits({
  edits,
  linkOf,
}: {
  edits: NonNullable<SpanNode['fork_edits']>
  linkOf?: (edit: ForkEdit) => string | null
}) {
  const { t } = useTranslation()
  return (
    <Alert tone="info">
      <div className="col-start-2 grid gap-2 text-[13px]">
        <p className="text-muted-foreground">{t('trace.explorer.forkEditsNote')}</p>
        {edits.map((edit, index) => {
          const href = linkOf?.(edit)
          return (
            <div key={index} className="grid gap-1">
              <p className="flex flex-wrap items-center gap-1 text-xs">
                <span>
                  {edit.type === 'edit_tool_call'
                    ? edit.replacement
                      ? t('trace.explorer.editCallReplaced', { id: edit.tool_call_id })
                      : t('trace.explorer.editCallRemoved', { id: edit.tool_call_id })
                    : t('trace.explorer.editResult', {
                        id: edit.tool_call_id ?? t('trace.explorer.wholeStep'),
                      })}
                </span>
                {href && (
                  <>
                    <span aria-hidden>·</span>
                    <RouterTextLink to={href} className="text-xs">
                      {kindLabelOf(edit.type)} fork
                    </RouterTextLink>
                  </>
                )}
              </p>
              {edit.type === 'edit_tool_call' && edit.replacement && (
                <CodePanel className="whitespace-pre-wrap">
                  {`${edit.replacement.function_name} ${JSON.stringify(edit.replacement.arguments, null, 2)}`}
                </CodePanel>
              )}
              {edit.type === 'edit_tool_result' && (
                <CodePanel className="whitespace-pre-wrap">{edit.replacement}</CodePanel>
              )}
            </div>
          )
        })}
      </div>
    </Alert>
  )
}
