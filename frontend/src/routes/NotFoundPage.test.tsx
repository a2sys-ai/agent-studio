import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import { NotFoundPage } from '@/routes/NotFoundPage'

function renderPage(menu?: 'experiments') {
  render(
    <MemoryRouter>
      <NotFoundPage menu={menu} />
    </MemoryRouter>,
  )
}

describe('NotFoundPage', () => {
  it.each([[undefined, 'Go to Experiments', '/experiments']] as const)(
    'menu %s links to its list',
    (menu, name, href) => {
      renderPage(menu)

      expect(screen.getByText('Page Not Found')).toBeInTheDocument()
      expect(screen.getByRole('link', { name })).toHaveAttribute('href', href)
    },
  )
})
