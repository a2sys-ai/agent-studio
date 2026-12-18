import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ShareBasisSelect } from '@/routes/runs/components/ShareBasisSelect'
import { tr } from '@/test/tr'

describe('ShareBasisSelect', () => {
  it('비율 라벨은 줄바꿈하지 않고 선택 상자는 내용 폭이다', () => {
    render(<ShareBasisSelect value="calls" onChange={() => {}} />)

    const trigger = screen.getByRole('combobox', { name: tr('runs.shareBasisSelect.triggerLabel') })
    expect(trigger).toHaveClass('w-auto')
    expect(trigger.closest('label')).toHaveClass('whitespace-nowrap')
  })
})
