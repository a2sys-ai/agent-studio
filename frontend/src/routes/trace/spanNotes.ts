import { createContext, useContext, type ReactNode } from 'react'

import type { SpanNode } from '@/api/queries/runs'

/**
 * Marks other screens add to Trace span rows and
 * details; nothing is added when no screen fills them.
 */
export type SpanNotes = {
  /** Mark after the row name */
  marks: (node: SpanNode) => ReactNode
  /** One-line meaning shown on row hover; empty string when none */
  title: (node: SpanNode) => string
  /** Box above the detail body */
  detail: (node: SpanNode) => ReactNode
}

export const SpanNotesContext = createContext<SpanNotes | null>(null)

export function useSpanNotes() {
  return useContext(SpanNotesContext)
}
