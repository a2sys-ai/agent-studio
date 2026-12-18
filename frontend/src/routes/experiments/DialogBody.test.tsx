import { act, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { DialogBody } from '@/routes/experiments/DialogBody'

const LINE = 'shadow-[0_1px_0_var(--border)]'

type Size = { scrollHeight: number; clientHeight: number }

/** jsdom does no layout, so the form height is fixed and ResizeObserver is called by hand. */
function renderBody(size: Size | ((form: HTMLElement) => Size)) {
  const callbacks: ResizeObserverCallback[] = []
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(callback: ResizeObserverCallback) {
        callbacks.push(callback)
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  for (const key of ['scrollHeight', 'clientHeight'] as const)
    vi.spyOn(HTMLElement.prototype, key, 'get').mockImplementation(function (this: HTMLElement) {
      return (typeof size === 'function' ? size(this) : size)[key]
    })
  render(
    <DialogBody className="extra" aria-label="body">
      <input />
    </DialogBody>,
  )
  const form = document.querySelector('form')!
  const resize = () =>
    act(() => callbacks.forEach((callback) => callback([], {} as ResizeObserver)))
  return { form, resize }
}

describe('DialogBody', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('넘치지 않으면 아래 선이 없다', () => {
    const { form } = renderBody({ scrollHeight: 300, clientHeight: 300 })

    expect(form).not.toHaveClass(LINE)
    expect(form).toHaveClass('extra')
    expect(form).toHaveAttribute('aria-label', 'body')
  })

  it('넘치면 레이아웃에 들지 않는 그림자로 아래 선을 긋는다', () => {
    const { form } = renderBody({ scrollHeight: 400, clientHeight: 300 })

    expect(form).toHaveClass(LINE)
  })

  it('선을 그어도 form 높이가 늘지 않아 다시 불려도 선이 그대로다', () => {
    // Measured from Connect GitHub. A border or vertical padding would add height and remove the
    // overflow.
    const takesSpace = (form: HTMLElement) =>
      /(^|\s)(border(-b)?|p-|py-|pb-|my-|mb-)/.test(form.className)
    const { form, resize } = renderBody((el) =>
      takesSpace(el)
        ? { scrollHeight: 653, clientHeight: 654 }
        : { scrollHeight: 645, clientHeight: 637 },
    )

    resize()
    resize()

    expect(form).toHaveClass(LINE)
    expect(takesSpace(form)).toBe(false)
  })

  it('크기가 바뀌어 넘침이 생기거나 없어지면 선이 따라간다', () => {
    const size = { scrollHeight: 300, clientHeight: 300 }
    const { form, resize } = renderBody(size)

    size.scrollHeight = 400
    resize()
    expect(form).toHaveClass(LINE)

    size.scrollHeight = 300
    resize()
    expect(form).not.toHaveClass(LINE)
  })
})
