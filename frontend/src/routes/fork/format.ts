import type { ForkRequest, Rollout, RolloutStep, SpanStep } from '@/api/queries/rollouts'
import i18n from '@/i18n'
import { forkPath, problemPath } from '@/routes/runs/paths'

/**
 * Values and rules shared by the fork screens: the `ForkDialog` draft (`ForkDraft`), how it becomes
 * a server request, and how rollout labels lead back to the original screen.
 */

/** Label keys; same as `LABEL_*` in the server's `services/rollouts.py`. */
export const LABEL_RUN = 'studio.run'
export const LABEL_TASK = 'studio.task'
export const LABEL_TRIAL = 'studio.trial'

/**
 * Short names of edit kinds, fitting the server's `ForkSpec.edit_kind` words to the screen width.
 */
const KIND_LABELS: Record<string, string> = {
  none: 'fork.format.kindNone',
  edit_tool_result: 'fork.format.kindResult',
  edit_tool_call: 'fork.format.kindCall',
  append_user_message: 'fork.format.kindMessage',
  override_model: 'fork.format.kindModel',
  override_agent: 'fork.format.kindAgent',
}

/**
 * Turns `append_user_message+override_model` into a short label; unknown words stay as they are.
 */
export function kindLabelOf(editKind: string | null): string {
  return (editKind ?? 'none')
    .split('+')
    .map((kind) => (KIND_LABELS[kind] ? i18n.t(KIND_LABELS[kind]) : kind))
    .join('+')
}

/**
 * Experiment and Run group shared by a fork and its
 * original run; a fork follows the original's group.
 */
export type ForkPlace = { experiment_id: string; variant_id: string }

/**
 * Screen where the rollout opens: the problem screen for a trial, the Fork screen for a fork.
 * Without `place`, the old problem address is used and redirects once the run loads.
 */
export function problemPathOf(rollout: Rollout, place?: ForkPlace): string | null {
  const run = rollout.labels[LABEL_RUN]
  const task = rollout.labels[LABEL_TASK]
  if (!run || !task) return null
  if (!place) return `/runs/${run}/problems/${encodeURIComponent(task)}`
  if (rollout.forked_from) return forkPath(place.experiment_id, run)
  return problemPath({ id: run, ...place }, task)
}

/**
 * The dialog's three edits. For a tool edit, the edited
 * side (call or result) sets the request's edit kind.
 */
export type ForkKind = 'none' | 'tool' | 'append_user_message'

export type ForkDraft = {
  kind: ForkKind
  /** Id of the call to edit */
  target: string
  /** Call arguments (JSON), starting with the original arguments */
  call: string
  /** Result of that call, starting with the original; editing the call resets and locks it */
  result: string
  /** Message to append */
  message: string
  /** Model to continue with; empty means the original model */
  model: string
  strict: boolean
}

export const EMPTY_DRAFT: ForkDraft = {
  kind: 'none',
  target: '',
  call: '',
  result: '',
  message: '',
  model: '',
  strict: false,
}

export const KINDS: { kind: ForkKind; labelKey: string }[] = [
  { kind: 'none', labelKey: 'fork.format.kindNone' },
  { kind: 'tool', labelKey: 'fork.format.choiceTool' },
  { kind: 'append_user_message', labelKey: 'fork.format.choiceMessage' },
]

function asText(value: unknown): string {
  if (value === null || value === undefined) return ''
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

/** Edits available on this step; steps without a call cannot take a tool edit. */
export function kindsOf(step: RolloutStep): ForkKind[] {
  return KINDS.map((one) => one.kind).filter(
    (kind) => kind !== 'tool' || step.tool_calls.length > 0,
  )
}

/**
 * Result of that call. Harnesses that keep one result per step instead of per call (terminus-2)
 * use that one result for every call.
 */
function resultOf(step: RolloutStep, target: string) {
  return (
    step.results.find((one) => one.call_id === target) ??
    (step.results.length === 1 && step.results[0].call_id == null ? step.results[0] : undefined)
  )
}

function originalCall(step: RolloutStep, target: string): string {
  const call = step.tool_calls.find((one) => one.tool_call_id === target)
  return call ? JSON.stringify(call.arguments, null, 2) : ''
}

export function originalResult(step: RolloutStep, target: string): string {
  return asText(resultOf(step, target)?.content)
}

/** Whether the call field differs from the original arguments; if so the result field is locked. */
export function callEdited(step: RolloutStep, draft: ForkDraft): boolean {
  return draft.call.trim() !== originalCall(step, draft.target).trim()
}

/**
 * Picking a target fills both fields with that call's
 * original arguments and result, so edits start from them.
 */
export function withTarget(step: RolloutStep, draft: ForkDraft, target: string): ForkDraft {
  return {
    ...draft,
    target,
    call: originalCall(step, target),
    result: originalResult(step, target),
  }
}

export function withKind(step: RolloutStep, draft: ForkDraft, kind: ForkKind): ForkDraft {
  const next = { ...draft, kind, message: '' }
  return kind === 'tool' ? withTarget(step, next, step.tool_calls[0]?.tool_call_id ?? '') : next
}

/**
 * Convert to the server request, or return why the input is invalid.
 * A tool edit that changes neither call nor result is rejected; a fork with no edit is "unchanged".
 */
export function toForkRequest(
  step: RolloutStep,
  point: SpanStep,
  draft: ForkDraft,
): { request: ForkRequest } | { error: string } {
  const base = {
    forked_from: { part: point.part, step_id: point.step_id },
    overrides: { model: draft.model.trim() || null, agent: null },
    replay: { strict: draft.strict },
  }
  if (draft.kind === 'none') return { request: { ...base, edits: [] } }
  if (draft.kind === 'append_user_message') {
    if (!draft.message.trim()) return { error: i18n.t('fork.format.messageRequired') }
    return {
      request: { ...base, edits: [{ type: 'append_user_message', content: draft.message }] },
    }
  }
  const call = step.tool_calls.find((one) => one.tool_call_id === draft.target)
  if (!call) return { error: i18n.t('fork.format.targetRequired') }
  if (callEdited(step, draft)) {
    let parsed: unknown
    try {
      parsed = JSON.parse(draft.call)
    } catch {
      return { error: i18n.t('fork.format.callNotObject') }
    }
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      return { error: i18n.t('fork.format.callNotObject') }
    }
    return {
      request: {
        ...base,
        edits: [
          {
            type: 'edit_tool_call',
            tool_call_id: call.tool_call_id,
            replacement: {
              function_name: call.function_name,
              arguments: parsed as Record<string, unknown>,
            },
          },
        ],
      },
    }
  }
  if (draft.result !== originalResult(step, draft.target)) {
    // null means the step-level result on the server; a
    // call without its own result is addressed by its id.
    const result = resultOf(step, draft.target)
    return {
      request: {
        ...base,
        edits: [
          {
            type: 'edit_tool_result',
            tool_call_id: result ? result.call_id : call.tool_call_id,
            replacement: draft.result,
          },
        ],
      },
    }
  }
  return { error: i18n.t('fork.format.nothingEdited') }
}
