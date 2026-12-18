import { useEffect, useState, type ReactNode } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import {
  ArrowDownToLineIcon,
  ArrowUpFromLineIcon,
  ChevronDownIcon,
  TriangleAlertIcon,
} from 'lucide-react'

import type { SpanStep } from '@/api/queries/rollouts'
import type { SpanNode } from '@/api/queries/runs'
import { Button } from '@/components/ui/button'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { StatusPill } from '@/components/ui/status-pill'
import { Tag } from '@/components/ui/tag'
import { cn } from '@/lib/utils'
import { hitRate, percent } from '@/routes/runs/format'
import { FoldBox } from '@/routes/trace/FoldBox'
import {
  FOLD_AT,
  isToolCall,
  kindColor,
  messagesOf,
  pairedCall,
  replyMessageOf,
  seconds,
  tokens,
  usd,
  withWhole,
  type Message,
  type SectionKey,
  type TraceModel,
} from '@/routes/trace/format'
import { benchmarkSpanSource, useSpanBody, type SpanSource } from '@/api/queries/spanSource'
import { SpanKindTag } from '@/routes/trace/SpanKindTag'
import { TurnShare } from '@/routes/trace/TurnTime'
import { turnMetrics } from '@/routes/trace/turnMetrics'

/** Prose the model wrote, set apart from machine text so both stay readable. */
const PROSE = 'max-w-[68ch] text-sm leading-[1.7] whitespace-pre-wrap'
const MACHINE =
  'max-h-70 overflow-auto rounded-md bg-panel-2 px-3.5 py-3 font-mono text-xs leading-[1.6] break-words whitespace-pre-wrap text-muted-foreground'
/** Record mark in the title row; neutral because it says where the span came from, not a status. */
const MARK = 'rounded-md bg-panel-3 px-1.5 py-px text-xs text-muted-foreground'
/**
 * Metric cells, at least as wide as the longest value
 * (`t+123.456s`, `$12.345678`); narrower ones overflow.
 */
const TILES =
  'mb-1 grid grid-cols-[repeat(auto-fit,minmax(104px,1fr))] overflow-hidden rounded-lg border'
/** Text link to the paired span; a button because it changes the selection, not the address. */
const JUMP =
  'cursor-pointer text-primary underline decoration-primary-line underline-offset-2 hover:decoration-primary'
/**
 * Scroll margin so section heads do not slide under the sticky bar; the value is the bar height
 * measured by `Pane` in `TracePanel` as `--nav-h`, so it grows when the bar wraps.
 */
export const ANCHOR = 'scroll-mt-[var(--nav-h,48px)]'

/**
 * The pane holds section folding and pair links, so spans in the full view do not fold separately.
 */
export type NodeControls = {
  folded: ReadonlySet<SectionKey>
  /** Passes the clicked head so the pane can keep it in place on screen after folding */
  onFold: (key: SectionKey, head: HTMLElement) => void
  onJump: (spanId: string) => void
  /**
   * Experiments screen style; the Workflows style folds consecutive
   * messages into one row and leaves empty tool output blank
   */
  experiments?: boolean
}

function asMessage(value: unknown): Message {
  return typeof value === 'object' && value !== null ? (value as Message) : {}
}

function stringOf(value: unknown) {
  if (value === null || value === undefined) return ''
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

/** Expand one selected span; fields vary by kind, so missing ones are not made up. */
export function TraceNode({
  source,
  node,
  model,
  controls,
  onFetched,
  marked = false,
  onFork,
  turnTime = false,
}: {
  /**
   * Source for the full body of truncated spans, from the same run as the list.
   * Inherited spans fetch theirs from the run and trial in `inherited_from`
   */
  source: SpanSource
  node: SpanNode
  model: TraceModel
  controls: NodeControls
  /** Lift the fetched full body to the pane; the model is rebuilt from it so pair links work */
  onFetched: (node: SpanNode) => void
  /** Node currently selected in the full view; not needed when only one is shown */
  marked?: boolean
  /**
   * Fork from this span's step; given only when the pane allows forking.
   * The entry sits only on the step's model response (`llm`), since the step is the unit of a fork.
   */
  onFork?: (step: SpanStep) => void
  /**
   * Show model time and a time split bar in turn details (Workflows run Trace only),
   * with turn time, token and cost fields from `turnMetrics`
   */
  turnTime?: boolean
}) {
  const { t } = useTranslation()
  const row = turnTime && node.kind === 'turn' ? turnMetrics(model, node) : null
  const duration = row ? row.duration : node.end - node.start
  const usage = node.usage

  return (
    // The selected span uses the table's selected-row surface;
    // panel-2 barely shows on cards and matches the inner pre.
    <div className={cn('pt-0.5 pb-1', marked && 'rounded-md bg-primary-weak/60')}>
      <div className="mb-2.5 flex flex-wrap items-center gap-2">
        <SpanKindTag kind={node.kind} />
        <b className="text-[13px]">{node.name}</b>
        <span className="font-mono text-xs text-muted-foreground">{node.span_id.slice(0, 8)}</span>
        {/* A null `ok` is unknown, so it is not written as a failure and gets no pill. */}
        {node.ok !== null && (
          <StatusPill tone={node.ok ? 'good' : 'crit'}>{node.ok ? 'ok' : 'failed'}</StatusPill>
        )}
        {/* An inherited span's position belongs to the original run, not this trial. */}
        {node.inherited_from && (
          <span
            title={t('trace.node.inheritedTitle', { trial: node.inherited_from.trial })}
            className={MARK}
          >
            {t('trace.node.inherited')}
          </span>
        )}
        {node.fork_point && (
          <span title={t('trace.node.forkPointTitle')} className={MARK}>
            {t('trace.node.forkPoint')}
          </span>
        )}
        {node.fork_edits && <span className={MARK}>{t('trace.node.forkEdited')}</span>}
        {onFork && node.kind === 'llm' && node.step && !node.inherited_from && (
          <Button size="xs" onClick={() => node.step && onFork(node.step)}>
            {t('trace.node.forkHere')}
          </Button>
        )}
      </div>

      <dl className={TILES}>
        <Tile label="duration" value={seconds(duration)} lead />
        <Tile label="start" value={`t+${(node.start - model.start).toFixed(3)}s`} />
        {row ? (
          <>
            <Tile label="model time" value={seconds(row.model)} />
            <Tile label="input" value={tokens(row.input)} />
            <Tile label="output" value={tokens(row.output)} />
            {usage && usage.reasoning_tokens !== null && (
              <Tile label="reasoning" value={tokens(usage.reasoning_tokens)} />
            )}
            <Tile
              label="cost"
              value={`${row.costMissing && row.cost !== null ? '≥ ' : ''}${usd(row.cost)}`}
            />
            <Tile label="cache read" value={tokens(row.cached)} />
            <Tile label="cache hit" value={percent(hitRate(row.cached, row.input))} />
          </>
        ) : (
          usage && (
            <>
              <Tile label="input" value={tokens(usage.input_tokens)} />
              <Tile label="output" value={tokens(usage.output_tokens)} />
              {usage.reasoning_tokens !== null && (
                <Tile label="reasoning" value={tokens(usage.reasoning_tokens)} />
              )}
              <Tile label="cost" value={usd(usage.cost_usd)} />
              <Tile label="cache read" value={tokens(usage.cached_tokens)} />
              <Tile
                label="cache hit"
                value={percent(hitRate(usage.cached_tokens, usage.input_tokens))}
              />
            </>
          )
        )}
      </dl>

      {row && <TurnShare row={row} />}

      {/* Values with no field above, carried only by Claude Code session spans. */}
      {node.details && (
        <KeyValue className="mt-2">
          {Object.entries(node.details).map(([label, value]) => (
            <KeyValueRow key={label} label={label}>
              {String(value)}
            </KeyValueRow>
          ))}
        </KeyValue>
      )}

      {/* Serving-side (vLLM) timing, only for calls matched with a serving record. */}
      {node.serving && (
        <dl aria-label="serving" className={cn('mt-2', TILES)}>
          <Tile label="queue" value={orDash(node.serving.queued)} />
          <Tile label="prefill" value={orDash(node.serving.prefill)} />
          <Tile label="decode" value={orDash(node.serving.decode)} />
          <Tile label="first token" value={orDash(node.serving.first_token)} />
          <Tile label="serving total" value={orDash(node.serving.total)} />
        </dl>
      )}

      {/* Input and output cost apart, since their prices differ. */}
      {usage && usage.prompt_cost_usd !== null && usage.completion_cost_usd !== null && (
        <p className="mt-2 font-mono text-xs text-muted-foreground tabular-nums">
          cost {usd(usage.cost_usd)} = prompt {usd(usage.prompt_cost_usd)} + completion{' '}
          {usd(usage.completion_cost_usd)}
        </p>
      )}

      {node.fork_edits && <ForkEdits edits={node.fork_edits} />}

      {node.error !== null && (
        <div data-section="error" className={ANCHOR}>
          <Block label="error" tone="err" size={node.error.length}>
            <pre className={MACHINE}>{node.error}</pre>
          </Block>
        </div>
      )}

      <Body
        // Inherited spans live in the original run's trace,
        // so the full fetch uses that run and trial.
        source={
          node.inherited_from
            ? benchmarkSpanSource(node.inherited_from.run_id, node.inherited_from.trial)
            : source
        }
        node={node}
        model={model}
        controls={controls}
        onFetched={onFetched}
      />
    </div>
  )
}

/**
 * Edits that forks from this point made to this span, which is the original record.
 * The edited step has no span of its own, so edits show only here.
 */
function ForkEdits({ edits }: { edits: NonNullable<SpanNode['fork_edits']> }) {
  const { t } = useTranslation()
  return (
    <section className="mt-3 overflow-hidden rounded-md border text-xs">
      <div className="flex items-start gap-2 border-b bg-muted/50 px-3 py-2">
        <TriangleAlertIcon aria-hidden className="mt-0.5 size-3.5 shrink-0 text-warn" />
        <p>{t('trace.node.forkEditsNote')}</p>
      </div>
      <div className="divide-y">
        {edits.map((edit, index) => (
          <div key={index} className="px-3 py-2">
            <p className="font-mono font-semibold">
              {edit.type === 'edit_tool_call'
                ? edit.replacement
                  ? t('trace.node.callReplaced', { id: edit.tool_call_id })
                  : t('trace.node.callRemoved', { id: edit.tool_call_id })
                : t('trace.node.resultReplaced', {
                    id: edit.tool_call_id ?? t('trace.node.wholeStep'),
                  })}
            </p>
            {edit.type === 'edit_tool_call' && edit.replacement && (
              <pre className={MACHINE}>
                {`${edit.replacement.function_name} ${JSON.stringify(edit.replacement.arguments, null, 2)}`}
              </pre>
            )}
            {edit.type === 'edit_tool_result' && <pre className={MACHINE}>{edit.replacement}</pre>}
          </div>
        ))}
      </div>
    </section>
  )
}

/**
 * Body of one span: input and output sections and full fetch of truncated bodies.
 * Inherited spans live in the original run's trace, so the full fetch uses that run and trial.
 */
export function SpanBody({
  source,
  node,
  model,
  controls,
  onFetched,
}: {
  source: SpanSource
  node: SpanNode
  model: TraceModel
  controls: NodeControls
  onFetched: (node: SpanNode) => void
}) {
  return (
    <Body
      source={
        node.inherited_from
          ? benchmarkSpanSource(node.inherited_from.run_id, node.inherited_from.trial)
          : source
      }
      node={node}
      model={model}
      controls={controls}
      onFetched={onFetched}
    />
  )
}

function Body({
  source,
  node: listed,
  model,
  controls,
  onFetched,
}: {
  /** Source for the full body of truncated spans, from the run that recorded the span */
  source: SpanSource
  node: SpanNode
  model: TraceModel
  controls: NodeControls
  onFetched: (node: SpanNode) => void
}) {
  // The list carries only the ends of long bodies; a span is fetched whole only on request,
  // and the body is lifted to the pane to rebuild the model.
  const cut = listed.input_truncated || listed.output_truncated
  // Track which span the request was for; the single-span pane reuses this component across spans,
  // so a plain flag would fetch the next truncated span without a click.
  const [wantedFor, setWantedFor] = useState<string | null>(null)
  const whole = useSpanBody(source, listed.span_id, cut && wantedFor === listed.span_id)
  // The pane holds it and rebuilds the model; holding it
  // here would keep pair links on the truncated list.
  useEffect(() => {
    if (whole.data) onFetched(whole.data)
  }, [whole.data, onFetched])
  // A single fetch has a limit too, since BigQuery does not return rows over 20MB.
  // If it is still truncated, keep the mark but fold the button since there is no way to get more.
  const node: SpanNode = whole.data ? withWhole(listed, whole.data) : listed

  return (
    <>
      {node.input_truncated || node.output_truncated ? (
        <Truncated
          node={node}
          loading={whole.isFetching}
          error={whole.error}
          onWant={
            whole.data
              ? null
              : () => {
                  // After a failure wantedFor already holds this span,
                  // so setting state again would not rerun the query.
                  if (whole.isError) void whole.refetch()
                  else setWantedFor(listed.span_id)
                }
          }
        />
      ) : null}
      <Sections node={node} model={model} controls={controls} />
    </>
  )
}

/** Note that the body was truncated, with how large each field was, and the full fetch. */
function Truncated({
  node,
  loading,
  error,
  onWant,
}: {
  node: SpanNode
  loading: boolean
  error: unknown
  /** null when still truncated after the single fetch; the rest is beyond the query limit */
  onWant: (() => void) | null
}) {
  const { t } = useTranslation()
  const sizes = [
    node.input_truncated && node.input_chars != null
      ? `input ${node.input_chars.toLocaleString('en-US')} chars`
      : null,
    node.output_truncated && node.output_chars != null
      ? `output ${node.output_chars.toLocaleString('en-US')} chars`
      : null,
  ].filter(Boolean)
  return (
    <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-md bg-panel-2 px-3 py-2 text-xs text-muted-foreground">
      <span>
        {t('trace.node.truncated', { sizes: sizes.join(' · ') })}{' '}
        {onWant ? t('trace.node.truncatedList') : t('trace.node.truncatedLimit')}
      </span>
      {onWant && (
        <button
          type="button"
          className={cn(JUMP, 'font-semibold disabled:cursor-default disabled:no-underline')}
          disabled={loading}
          onClick={onWant}
        >
          {loading ? t('trace.node.fetching') : t('trace.node.fetchAll')}
        </button>
      )}
      {error ? <span className="text-crit">{t('trace.node.fetchFailed')}</span> : null}
    </div>
  )
}

function CarriedFold({
  card,
  count,
  roles,
  children,
}: {
  card: boolean
  count: number
  roles: (string | undefined)[]
  children: ReactNode
}) {
  const { t } = useTranslation()
  if (!card)
    return (
      <details className="mb-2">
        <summary className="cursor-pointer text-xs text-muted-foreground select-none hover:text-foreground">
          carried over · {count} messages
          <span className="ml-1.5">{t('trace.node.sameAsPrevious')}</span>
        </summary>
        {children}
      </details>
    )
  const counts = new Map<string, number>()
  for (const role of roles) counts.set(role ?? '?', (counts.get(role ?? '?') ?? 0) + 1)
  const summary = [...counts].map(([role, n]) => (n > 1 ? `${role} ×${n}` : role)).join(', ')
  return (
    <FoldBox title={t('trace.node.carriedTitle', { count })} summary={summary} className="mb-2">
      <p className="mb-2 text-xs text-muted-foreground">{t('trace.node.carriedNote')}</p>
      {children}
    </FoldBox>
  )
}

function Sections({
  node,
  model,
  controls,
}: {
  node: SpanNode
  model: TraceModel
  controls: NodeControls
}) {
  const { t } = useTranslation()
  const section = (key: 'input' | 'output') => ({
    id: key,
    folded: controls.folded.has(key),
    onFold: (head: HTMLElement) => controls.onFold(key, head),
  })
  const chars = (text: string) => `${text.length.toLocaleString('en-US')} chars`

  if (node.kind === 'turn') {
    // Body and size label share one string, so JSON.stringify runs once.
    const input = stringOf(node.input)
    const output = stringOf(node.output)
    return (
      <>
        <Section
          {...section('input')}
          label="input · prompt"
          sub={t('trace.node.turnPrompt')}
          size={chars(input)}
        >
          <p className={PROSE}>{input}</p>
        </Section>
        <Section {...section('output')} label="output · final response" size={chars(output)} out>
          <p className={PROSE}>{output}</p>
        </Section>
      </>
    )
  }

  if (node.kind === 'step') {
    const inside = model.children.get(node.span_id) ?? []
    // Do not assume both fields are empty; the stored columns are unconstrained and may carry
    // values, which would otherwise be hidden.
    const carried = node.input !== null || node.output !== null
    const raw = JSON.stringify({ input: node.input, output: node.output }, null, 2)

    return (
      <>
        <p className="mt-2.5 max-w-[68ch] text-xs leading-relaxed text-muted-foreground">
          <Trans
            i18nKey="trace.node.stepNote"
            values={{
              inside: inside.length > 0 ? t('trace.node.stepInside', { count: inside.length }) : '',
            }}
            components={{ mono: <span className="font-mono" /> }}
          />
          {!carried && t('trace.node.stepEmpty')}
        </p>
        {carried && (
          <Block label="raw" tone="unknown" size={raw.length}>
            <pre className={MACHINE}>{raw}</pre>
          </Block>
        )}
      </>
    )
  }

  if (node.kind === 'llm') {
    const messages = messagesOf(node)
    const carried = Math.min(model.carried.get(node.span_id) ?? 0, messages.length)
    const reply = replyMessageOf(node)
    const raw = JSON.stringify(node.output, null, 2)

    return (
      <>
        {/* Claude Code session requests do not keep the sent conversation, so no input. */}
        {node.input !== null && (
          <Section
            {...section('input')}
            label="input · conversation"
            sub={`messages ${messages.length}${carried ? ` · new ${messages.length - carried}` : ''}`}
            size={`messages ${messages.length}`}
          >
            {messages.length === 0 ? (
              <p className="max-w-[68ch] text-xs text-muted-foreground">
                {t('trace.node.notMessages')}
              </p>
            ) : (
              <>
                {/* Fold what matches the previous call to show what this one added. */}
                {carried > 0 && (
                  <CarriedFold
                    card={controls.experiments === true}
                    count={carried}
                    roles={messages.slice(0, carried).map((message) => asMessage(message).role)}
                  >
                    {messages.slice(0, carried).map((message, index) => (
                      <MessageCard
                        key={index}
                        message={asMessage(message)}
                        owner={node}
                        model={model}
                        onJump={controls.onJump}
                      />
                    ))}
                  </CarriedFold>
                )}
                {messages.slice(carried).map((message, index) => (
                  <MessageCard
                    key={index}
                    message={asMessage(message)}
                    owner={node}
                    model={model}
                    onJump={controls.onJump}
                    fresh
                  />
                ))}
              </>
            )}
          </Section>
        )}
        {/* Steps that only call tools have no reply text; like input, no empty field is shown. */}
        {reply && (
          <Section
            {...section('output')}
            label="output · assistant"
            sub={`role ${reply.role ?? '?'}`}
            size={`${raw.length.toLocaleString('en-US')} chars`}
            out
          >
            <MessageCard
              message={reply}
              owner={node}
              model={model}
              onJump={controls.onJump}
              fresh
              tag="response"
            />
            <Fold summary={`raw JSON · ${raw.length.toLocaleString('en-US')} chars`}>
              <pre className={MACHINE}>{raw}</pre>
            </Fold>
          </Section>
        )}
      </>
    )
  }

  if (isToolCall(node.kind)) {
    // Same value as `output.tool_calls[].id` of the earlier `llm` span, linking a tool call
    // to the model call that requested it.
    const requester =
      node.tool_call_id === null ? undefined : pairedCall(model, node, node.tool_call_id)?.llm
    const input = stringOf(node.input)
    const output =
      stringOf(node.output) || (controls.experiments && node.error !== null ? node.error : '')
    return (
      <>
        <p className="mt-2.5 font-mono text-xs text-muted-foreground">
          tool_call_id{' '}
          {requester ? (
            <button
              type="button"
              className={JUMP}
              title={t('trace.node.jumpToRequester')}
              onClick={() => controls.onJump(requester.span_id)}
            >
              {node.tool_call_id}
            </button>
          ) : (
            (node.tool_call_id ?? '—')
          )}
        </p>
        <Section {...section('input')} label="input · arguments" size={chars(input)}>
          <pre className={MACHINE}>{input}</pre>
        </Section>
        <Section {...section('output')} label="output · result" size={chars(output)} out>
          <pre className={MACHINE}>{output}</pre>
        </Section>
      </>
    )
  }

  if (node.kind === 'user' || node.kind === 'system') {
    // ATIF user and system steps (#1849, harbor `spans.py` `from_atif`) and the user message a fork
    // appended after its branch point (backend `fork_point_spans`). The model receives only this
    // text in its next call, so only it is shown.
    const input = stringOf(node.input)
    return (
      <Section {...section('input')} label="message" size={chars(input)}>
        <pre className={MACHINE}>{input}</pre>
      </Section>
    )
  }

  // Anything other than the five known kinds is shown as is; assuming tool would invent fields.
  const raw = JSON.stringify({ input: node.input, output: node.output }, null, 2)
  return (
    <>
      <p className="mt-2.5 max-w-[68ch] text-xs text-muted-foreground">
        <Trans
          i18nKey="trace.node.unknownKind"
          values={{ kind: node.kind }}
          components={{ mono: <span className="font-mono" /> }}
        />
      </p>
      <Block label="raw" tone="unknown" size={raw.length}>
        <pre className={MACHINE}>{raw}</pre>
      </Block>
    </>
  )
}

/** Values missing from the serving span show —, since 0 would look like a measurement. */
function orDash(value: number | null) {
  return value === null ? '—' : seconds(value)
}

function Tile({ label, value, lead = false }: { label: string; value: string; lead?: boolean }) {
  // 0 is a value, so it is only dimmed; — means the field is absent.
  const zero = value === '0' || value === '$0.000000'

  return (
    // Each cell draws right and bottom borders pushed 1px outside
    // the box, so lines stay between cells however it wraps.
    <div className="-mr-px -mb-px min-w-0 border-r border-b px-3 py-2">
      <dt className="text-xs whitespace-nowrap text-muted-foreground">{label}</dt>
      <dd
        className={cn(
          'font-mono text-[13px] font-semibold whitespace-nowrap tabular-nums',
          lead && 'text-primary',
          zero && 'font-normal text-muted-foreground',
        )}
      >
        {value}
      </dd>
    </div>
  )
}

/**
 * Sections splitting what went in from what came out, with the head arrow as direction.
 * Clicking the head folds it; a folded head shows the size instead of `sub`.
 */
function Section({
  id,
  label,
  sub,
  size,
  folded,
  onFold,
  out = false,
  children,
}: {
  id: 'input' | 'output'
  label: string
  sub?: string
  /** Size shown in the head when folded, such as `messages 4` or `1,212 chars` */
  size: string
  folded: boolean
  onFold: (head: HTMLElement) => void
  out?: boolean
  children: ReactNode
}) {
  const { t } = useTranslation()
  return (
    <div data-section={id} className={cn('mt-4 border-t pt-3', ANCHOR, folded ? 'pb-0.5' : 'pb-2')}>
      <button
        type="button"
        aria-expanded={!folded}
        onClick={(event) => onFold(event.currentTarget)}
        className={cn(
          'flex w-full cursor-pointer items-center gap-2 rounded-md pr-1 text-left text-xs hover:bg-panel-2',
          !folded && 'mb-2',
        )}
      >
        <ChevronDownIcon
          aria-hidden
          className={cn('size-3.5 shrink-0 text-muted-foreground', folded && '-rotate-90')}
        />
        {out ? (
          <ArrowUpFromLineIcon aria-hidden className="size-3.5 shrink-0 text-chart-2" />
        ) : (
          <ArrowDownToLineIcon aria-hidden className="size-3.5 shrink-0 text-primary" />
        )}
        <b className="font-semibold">{label}</b>
        {folded ? (
          <span className="ml-auto text-muted-foreground">{t('trace.node.folded', { size })}</span>
        ) : (
          sub && <span className="ml-auto text-muted-foreground">{sub}</span>
        )}
      </button>
      {!folded && children}
    </div>
  )
}

/** Chunks over 1,200 characters fold, with their size in the summary. */
function Block({
  label,
  tone,
  size,
  children,
}: {
  label: string
  tone: 'err' | 'unknown'
  size: number
  children: ReactNode
}) {
  const heading = cn(
    'mt-4 mb-1.5 flex items-center gap-1.5 text-xs font-semibold',
    tone === 'err' ? 'text-crit' : 'text-muted-foreground',
  )

  if (size <= FOLD_AT) {
    return (
      <>
        <p className={heading}>{label}</p>
        {children}
      </>
    )
  }
  return (
    <details>
      <summary className={cn(heading, 'cursor-pointer select-none')}>
        {label} · {size.toLocaleString('en-US')} chars
      </summary>
      {children}
    </details>
  )
}

/** Footnote that is always folded; the raw text is needed only for cross-checking. */
function Fold({ summary, children }: { summary: string; children: ReactNode }) {
  return (
    <details className="mt-1.5">
      <summary className="cursor-pointer text-xs text-muted-foreground select-none hover:text-foreground">
        {summary}
      </summary>
      <div className="mt-1.5">{children}</div>
    </details>
  )
}

function MessageCard({
  message,
  owner,
  model,
  onJump,
  fresh = false,
  tag,
}: {
  message: Message
  /** llm span carrying this message; pairs are searched within its turn */
  owner: SpanNode
  model: TraceModel
  onJump: (spanId: string) => void
  /** Message newly added in this call, shown apart from carried ones */
  fresh?: boolean
  tag?: string
}) {
  const { t } = useTranslation()
  const parts: ReactNode[] = []
  let chars = 0

  if (message.reasoning) {
    chars += message.reasoning.length
    parts.push(
      <Labelled key="reasoning" label="reasoning">
        <p className={PROSE}>{message.reasoning}</p>
      </Labelled>,
    )
  }
  if (message.content !== null && message.content !== undefined && message.content !== '') {
    const text = stringOf(message.content)
    chars += text.length
    parts.push(
      <Labelled key="content" label={message.reasoning ? 'content' : undefined}>
        <p className={PROSE}>{text}</p>
      </Labelled>,
    )
  }
  // Producers sometimes include null entries; skip non-arrays and empty entries.
  const toolCalls = Array.isArray(message.tool_calls)
    ? message.tool_calls.filter((call) => call !== null)
    : []
  if (toolCalls.length > 0) {
    const calls = toolCalls.map(
      (call) => [`${call.function?.name} ${call.function?.arguments}   `, call.id] as const,
    )
    // Count line breaks between lines too, so the head number matches the drawn length.
    chars +=
      calls.reduce((sum, [head, id]) => sum + head.length + (id?.length ?? 0), 0) +
      Math.max(0, calls.length - 1)
    parts.push(
      <Labelled key="tool_calls" label={`tool_calls ${toolCalls.length}`}>
        {/* The id links to the tool span that ran this call, when it exists. */}
        <pre className={MACHINE}>
          {calls.map(([head, id], index) => {
            const executor = id === undefined ? undefined : pairedCall(model, owner, id)?.tool
            return (
              <span key={index}>
                {index > 0 && '\n'}
                {head}
                {executor ? (
                  <button
                    type="button"
                    className={JUMP}
                    title={t('trace.node.jumpToExecutor')}
                    onClick={() => onJump(executor.span_id)}
                  >
                    {id}
                  </button>
                ) : (
                  id
                )}
              </span>
            )
          })}
        </pre>
      </Labelled>,
    )
  }
  if (message.tool_call_id) {
    parts.push(
      <Labelled key="tool_call_id" label="tool_call_id">
        <p className="font-mono text-xs text-muted-foreground">{message.tool_call_id}</p>
      </Labelled>,
    )
  }
  if (parts.length === 0) {
    const raw = JSON.stringify(message, null, 2)
    chars = raw.length
    parts.push(
      <pre key="raw" className={MACHINE}>
        {raw}
      </pre>,
    )
  }

  return (
    <div className={cn('mt-2 overflow-hidden rounded-lg border', fresh && 'border-primary-line')}>
      <div className="flex items-center gap-2 border-b bg-muted/50 px-2.5 py-1 text-xs text-muted-foreground">
        <Tag color={roleColor(message.role)} className="shrink-0">
          {message.role ?? '?'}
        </Tag>
        {tag && <span>{tag}</span>}
        <span className="ml-auto">{chars.toLocaleString('en-US')} chars</span>
      </div>
      <div className="px-2.5 py-2">{parts}</div>
    </div>
  )
}

/**
 * The three roles share colors with the span kinds, as the same participants of one conversation.
 * `system` and unknown roles have no paired span and keep the neutral kind color.
 */
function roleColor(role: string | undefined) {
  if (role === 'assistant') return kindColor('llm')
  if (role === 'tool') return kindColor('tool')
  if (role === 'user') return kindColor('turn')
  return kindColor('')
}

function Labelled({ label, children }: { label?: string; children: ReactNode }) {
  return (
    <>
      {label && <p className="mt-2.5 mb-1 text-xs text-muted-foreground first:mt-0">{label}</p>}
      {children}
    </>
  )
}
