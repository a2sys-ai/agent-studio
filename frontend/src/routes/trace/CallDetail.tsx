import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import type { SpanNode } from '@/api/queries/runs'
import { Button } from '@/components/ui/button'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { Tag, type TagColor } from '@/components/ui/tag'
import { hookAttrs, hookTarget, type TraceModel } from '@/routes/trace/format'

/** Name row of one field in the span detail, with room for a short value on the right. */
function Label({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
      <span className="flex items-center gap-1 text-xs font-semibold text-muted-foreground">
        {children}
      </span>
      {aside && <span className="text-xs text-muted-foreground">{aside}</span>}
    </div>
  )
}

/**
 * Tool names the llm call sent; there is no API for definition bodies.
 * Sent names, nothing sent (`[]`), sent as prompt text and no record each read differently.
 */
export function ToolsSent({ node }: { node: SpanNode }) {
  const { t } = useTranslation()
  const attrs = node.attrs ?? {}
  const format = attrs.request_tool_format
  const tools = Array.isArray(attrs.request_tools)
    ? attrs.request_tools.filter((name): name is string => typeof name === 'string')
    : null
  let body: ReactNode
  if (format === undefined && tools === null)
    body = (
      <>
        <Tag>{t('trace.callDetail.notCollected')}</Tag>
        <Note>{t('trace.callDetail.notCollectedNote')}</Note>
      </>
    )
  else if (format === 'text')
    body = (
      <>
        <Tag color="blue">prompt</Tag>
        <Note>{t('trace.callDetail.promptTools')}</Note>
      </>
    )
  else if (!tools || tools.length === 0)
    body = (
      <>
        <Tag color="blue">native</Tag>
        <span className="font-mono text-xs">[]</span>
        <Note>{t('trace.callDetail.noTools')}</Note>
      </>
    )
  else
    body = (
      <>
        <Tag color="blue">native</Tag>
        <span className="inline-flex flex-wrap gap-1">
          {tools.map((name) => (
            <span
              key={name}
              className="rounded-[4px] border bg-card px-1.5 font-mono text-xs leading-[18px]"
            >
              {name}
            </span>
          ))}
        </span>
      </>
    )
  return (
    <div data-call="tools-sent" role="group" aria-label="tools sent">
      <Label>Tools sent</Label>
      <div className="flex flex-wrap items-center gap-2">{body}</div>
    </div>
  )
}

function Note({ children }: { children: ReactNode }) {
  return <span className="text-xs text-muted-foreground">{children}</span>
}

/** Tag colors of hook outcomes: orange for changed values, red for blocked or failed. */
const OUTCOME_COLOR: Record<string, TagColor> = {
  changed: 'amber',
  blocked: 'red',
  error: 'red',
  cancelled: 'red',
}

/**
 * Detail of a hook span, which has no body, only attrs.
 * The target call is the one the hook wraps; clicking it goes to that span.
 */
export function HookDetail({
  node,
  model,
  onJump,
}: {
  node: SpanNode
  model: TraceModel
  onJump: (spanId: string) => void
}) {
  const { t } = useTranslation()
  const attrs = hookAttrs(node)
  const target = hookTarget(model, node)
  const mono = (value: string | null) => <span className="font-mono">{value ?? '—'}</span>
  return (
    <KeyValue>
      <KeyValueRow label={t('trace.callDetail.point')}>{mono(attrs.point)}</KeyValueRow>
      <KeyValueRow label="hook">{mono(attrs.hook)}</KeyValueRow>
      <KeyValueRow label="extension">{mono(attrs.extension)}</KeyValueRow>
      <KeyValueRow label={t('trace.callDetail.outcome')}>
        <Tag color={(attrs.outcome && OUTCOME_COLOR[attrs.outcome]) || 'gray'}>
          {attrs.outcome ?? t('trace.callDetail.unknown')}
        </Tag>
      </KeyValueRow>
      <KeyValueRow label={t('trace.callDetail.target')}>
        <span className="inline-flex flex-wrap items-center gap-2">
          {target ? (
            <Button variant="link" size="xs" onClick={() => onJump(target.span_id)}>
              {target.kind} {target.name}
            </Button>
          ) : (
            <span className="text-xs text-muted-foreground">{t('trace.callDetail.none')}</span>
          )}
          {attrs.call_id && (
            <span className="text-xs text-muted-foreground">call_id {attrs.call_id}</span>
          )}
        </span>
      </KeyValueRow>
    </KeyValue>
  )
}
