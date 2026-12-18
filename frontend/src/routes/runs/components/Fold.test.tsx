import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { Fold } from '@/routes/runs/components/Fold'

describe('Fold', () => {
  it('디자인 시스템 collapsible 의 트리거로 열고 닫는다', async () => {
    render(
      <Fold title="자세히" summary="요약">
        <p>본문</p>
      </Fold>,
    )
    const trigger = screen.getByRole('button', { name: /자세히/ })

    expect(trigger).toHaveAttribute('data-slot', 'collapsible-trigger')
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByText('요약')).toHaveAttribute('data-slot', 'collapsible-summary')
    expect(screen.queryByText('본문')).not.toBeInTheDocument()

    await userEvent.click(trigger)

    expect(trigger).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('본문')).toBeVisible()
  })

  it('defaultOpen 이면 열린 채로 시작한다', () => {
    render(
      <Fold title="자세히" defaultOpen>
        <p>본문</p>
      </Fold>,
    )

    expect(screen.getByText('본문')).toBeVisible()
  })
})
