import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { describe, expect, it } from 'vitest'

import { createQueryClient } from '@/app/queryClient'
import { appRoutes } from '@/app/router'
import { tr } from '@/test/tr'

function renderAt(path: string) {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter(appRoutes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  )
}

describe('appRoutes', () => {
  it('가이드는 사이드바 없이 열린다', async () => {
    renderAt('/guide')

    expect(await screen.findByRole('heading', { name: 'User Guide' })).toBeInTheDocument()
    expect(
      screen.queryByRole('navigation', { name: tr('common.appLayout.mainMenu') }),
    ).not.toBeInTheDocument()
  })

  it('가이드는 사이드바 없이 Back 으로 Experiments 에 돌아간다', async () => {
    renderAt('/guide')

    expect(await screen.findByRole('link', { name: 'Back' })).toHaveAttribute(
      'href',
      '/experiments',
    )
  })
})
