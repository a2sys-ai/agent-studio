import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { TagsInput } from '@/routes/experiments/TagsInput'
import { tr } from '@/test/tr'

function renderInput(value: string[], onChange = vi.fn()) {
  render(
    <TagsInput
      id="tags"
      value={value}
      onChange={onChange}
      typed=""
      onTypedChange={() => {}}
      suggestions={[]}
    />,
  )
  return onChange
}

describe('TagsInput', () => {
  it('태그를 디자인 시스템 Tag 로 그리고 칩 입력 여백을 쓴다', () => {
    renderInput(['baseline', 'sweep'])

    const tags = document.querySelectorAll('[data-slot=tag]')
    expect([...tags].map((tag) => tag.textContent)).toEqual(['baseline', 'sweep'])
    const root = document.querySelector('[data-slot=chips-input]')
    expect(root).toHaveClass('gap-1', 'px-1')
    expect(screen.getByRole('textbox')).toHaveClass('h-[22px]', 'px-1.5')
  })

  it('placeholder 는 태그가 없을 때만 baseline 이다', () => {
    const { unmount } = render(
      <TagsInput
        id="a"
        value={[]}
        onChange={vi.fn()}
        typed=""
        onTypedChange={() => {}}
        suggestions={[]}
      />,
    )
    expect(screen.getByRole('textbox')).toHaveAttribute('placeholder', 'baseline')
    unmount()
    renderInput(['sweep'])
    expect(screen.getByRole('textbox')).toHaveAttribute('placeholder', '')
  })

  it('× 로 태그를 뺀다', async () => {
    const onChange = renderInput(['baseline', 'sweep'])

    await userEvent.click(
      screen.getByRole('button', { name: tr('common.tag.remove', { name: 'baseline' }) }),
    )

    expect(onChange).toHaveBeenCalledWith(['sweep'])
  })
})
