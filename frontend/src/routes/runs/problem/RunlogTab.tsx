import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import { useRunlog, type RunlogRecord, type SpanNode } from '@/api/queries/runs'
import { RouterTextLink } from '@/components/RouterTextLink'
import { CodePanel } from '@/components/ui/code-panel'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { Tag } from '@/components/ui/tag'
import { Hint, PanelBox } from '@/routes/runs/components/Section'
import { hookAttrs, seconds, turnOf, type TraceModel } from '@/routes/trace/format'

type LevelFilter = 'all' | 'hot'

/**
 * Run log tab: every record of the trial's execution log (`agent/run.jsonl`) in file order.
 * A record's span comes only from `span_id`; guessing by time would pick the wrong span.
 */
export function RunlogTab({
  runId,
  trial,
  live,
  model,
  traceTo,
}: {
  runId: string
  trial: string | null
  live: boolean
  /** Trace of the same trial, source of link text and the time origin */
  model: TraceModel | null
  /** Trace tab address with that span selected */
  traceTo: (spanId: string) => string
}) {
  const { t } = useTranslation()
  // The execution log uploads only after the trial ends, so it is not requested while running.
  const runlog = useRunlog(runId, trial ?? '', !live)
  const [filter, setFilter] = useState<LevelFilter>('all')
  const [open, setOpen] = useState<ReadonlySet<number>>(new Set())

  const panel = (body: ReactNode, aside?: string) => (
    <PanelBox title="Run log" aside={aside}>
      {body}
    </PanelBox>
  )
  if (live || !trial) return panel(<Hint>{t('runs.runlogTab.live')}</Hint>)
  if (runlog.isPending) return panel(<Hint>{t('runs.runlogTab.loading')}</Hint>)
  if (runlog.error || runlog.data?.unreadable)
    return panel(<Hint>{t('runs.runlogTab.unreadable')}</Hint>)
  const records = runlog.data?.records ?? []
  if (records.length === 0) return panel(<Hint>{t('runs.runlogTab.empty')}</Hint>)

  const hot = records.filter((record) => record.level === 'warn' || record.level === 'error')
  // Number rows by position in the file so expanded rows stay expanded through filtering.
  const rows = records
    .map((record, index) => ({ record, index }))
    .filter(({ record }) => filter === 'all' || hot.includes(record))
  const origin = model?.start ?? records[0].ts
  const toggle = (index: number) =>
    setOpen((now) => {
      const next = new Set(now)
      if (next.has(index)) next.delete(index)
      else next.add(index)
      return next
    })

  return panel(
    <div className="grid gap-2">
      {runlog.data?.truncated && (
        <Hint>{t('runs.runlogTab.truncated', { records: records.length.toLocaleString() })}</Hint>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Segmented
          size="sm"
          aria-label="level"
          value={filter}
          onValueChange={(value) => setFilter(value as LevelFilter)}
        >
          <SegmentedItem value="all">
            {t('runs.runlogTab.all', { total: records.length })}
          </SegmentedItem>
          <SegmentedItem value="hot">warn, error {hot.length}</SegmentedItem>
        </Segmented>
        <Hint>{t('runs.runlogTab.rowHint')}</Hint>
      </div>
      {rows.length === 0 ? (
        <Hint>{t('runs.runlogTab.noHot')}</Hint>
      ) : (
        <div className="grid overflow-hidden rounded-md border">
          {rows.map(({ record, index }) => (
            <Line
              key={index}
              record={record}
              at={Math.max(0, record.ts - origin)}
              open={open.has(index)}
              onToggle={() => toggle(index)}
              node={record.span_id ? (model?.byId.get(record.span_id) ?? null) : null}
              model={model}
              traceTo={traceTo}
            />
          ))}
        </div>
      )}
    </div>,
    runlog.data?.truncated ? t('runs.runlogTab.overLimit') : undefined,
  )
}

function Line({
  record,
  at,
  open,
  onToggle,
  node,
  model,
  traceTo,
}: {
  record: RunlogRecord
  /** Seconds from the trial start */
  at: number
  open: boolean
  onToggle: () => void
  /** Span the record's `span_id` points to; null when missing or absent from the trace */
  node: SpanNode | null
  model: TraceModel | null
  traceTo: (spanId: string) => string
}) {
  const { t } = useTranslation()
  // If the process ends inside a hook, only hook.enter remains and its span_id is not in the trace.
  const unfinished = record.kind === 'hook.enter' && node === null
  const body =
    typeof record.fields === 'string' ? record.fields : JSON.stringify(record.fields, null, 2)
  return (
    <div className="border-t first:border-t-0">
      <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,280px)] items-center gap-2 px-2.5 hover:bg-accent">
        <button
          type="button"
          aria-expanded={open}
          onClick={onToggle}
          className="grid min-w-0 grid-cols-[72px_52px_minmax(0,1fr)] items-center gap-2 py-[5px] text-left"
        >
          <span className="font-mono text-xs text-muted-foreground tabular-nums">
            +{seconds(at)}
          </span>
          <Level level={record.level} />
          <span className="min-w-0 truncate">
            <span className="font-mono text-xs">{record.kind}</span>{' '}
            <span className="text-xs">{record.summary}</span>
          </span>
        </button>
        <span>
          {unfinished && (
            <Tag color="amber" title={t('runs.runlogTab.unfinishedHookTitle')}>
              {t('runs.runlogTab.unfinishedHook')}
            </Tag>
          )}
        </span>
        <span className="min-w-0 truncate text-right">
          {node && model ? (
            <RouterTextLink
              to={traceTo(node.span_id)}
              title={t('runs.runlogTab.spanLinkTitle')}
              className="text-xs"
            >
              {linkLabel(model, node)}
            </RouterTextLink>
          ) : (
            <span className="text-xs text-muted-foreground" title={t('runs.runlogTab.noSpanTitle')}>
              {t('runs.runlogTab.noSpan')}
            </span>
          )}
        </span>
      </div>
      {open && (
        <div className="grid gap-1.5 px-2.5 pb-2">
          {record.fields_truncated && (
            <Hint>
              {t('runs.runlogTab.fieldsTruncated', {
                chars: record.fields_chars.toLocaleString(),
              })}
            </Hint>
          )}
          <CodePanel className="whitespace-pre-wrap">{body}</CodePanel>
        </div>
      )}
    </div>
  )
}

/**
 * warn and error get tags while info is dimmed text;
 * boxing info too would bury warnings on most lines.
 */
function Level({ level }: { level: string }) {
  if (level === 'warn') return <Tag color="amber">warn</Tag>
  if (level === 'error') return <Tag color="red">error</Tag>
  return <span className="pl-[9px] font-mono text-xs text-muted-foreground">{level}</span>
}

/**
 * Link text: turn number and tree row name (`turn 2 › llm …`), since turn spans share the
 * agent's name. Hooks show only the hook name, as in the tree.
 */
function linkLabel(model: TraceModel, node: SpanNode) {
  const turn = turnOf(model, node)
  const number = turn ? model.ordered.filter((one) => one.kind === 'turn').indexOf(turn) + 1 : 0
  if (node.kind === 'turn') return number ? `turn ${number}` : node.name
  const name =
    node.kind === 'hook'
      ? `hook ${hookAttrs(node).hook ?? node.name}`
      : node.name.startsWith(node.kind)
        ? node.name
        : `${node.kind} ${node.name}`
  return number ? `turn ${number} › ${name}` : name
}
