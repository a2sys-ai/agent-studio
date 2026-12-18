import { act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { vi } from 'vitest'

/** `TooltipProvider`'s default delayDuration; tooltips open this long after hovering. */
const OPEN_DELAY_MS = 300

/** Hover the trigger and skip the tooltip open delay instead of really waiting. */
export async function hoverTooltip(trigger: Element) {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    await userEvent.hover(trigger)
    await act(() => vi.advanceTimersByTimeAsync(OPEN_DELAY_MS))
  } finally {
    vi.useRealTimers()
  }
}
