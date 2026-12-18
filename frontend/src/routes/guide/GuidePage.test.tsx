import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { afterEach, describe, expect, it } from 'vitest'

import i18n from '@/i18n'
import { GuidePage } from '@/routes/guide/GuidePage'
import { tr } from '@/test/tr'

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/experiments" element={<Where />} />
        <Route path="/guide/:section?" element={<GuidePage />} />
      </Routes>
    </MemoryRouter>,
  )
}

afterEach(() => {
  localStorage.clear()
})

describe('GuidePage', () => {
  it('목차가 14절을 걸고 각 항목이 그 절의 경로를 가리킨다', () => {
    renderAt('/guide')
    const toc = screen.getByRole('navigation', { name: tr('guide.page.tocLabel') })

    const links = within(toc).getAllByRole('link')

    expect(links).toHaveLength(14)
    expect(links[0]).toHaveAttribute('href', '/guide/about')
    expect(links.at(-1)).toHaveAttribute('href', '/guide/api')
  })

  it('nests the table of contents: Fork under Experiments, Experiments under GYM', () => {
    renderAt('/guide')
    const toc = screen.getByRole('navigation', { name: tr('guide.page.tocLabel') })
    /** The list item holding the link, which also holds the link's children. */
    const itemOf = (name: string | RegExp) =>
      within(toc).getByRole('link', { name }).closest('li') as HTMLElement

    const gym = itemOf(/GYM/)
    const experiments = itemOf(/Experiments/)

    expect(within(gym).getByRole('link', { name: /Experiments/ })).toBeInTheDocument()
    expect(within(gym).getByRole('link', { name: /Datasets/ })).toBeInTheDocument()
    expect(within(experiments).getByRole('link', { name: /Fork/ })).toBeInTheDocument()
    expect(within(experiments).queryByRole('link', { name: /Datasets/ })).not.toBeInTheDocument()
    expect(within(itemOf(/^\d+Settings$/)).getByRole('link', { name: /Users/ })).toBeInTheDocument()
  })

  it('절을 안 적으면 첫 절이 열린다', () => {
    renderAt('/guide')

    expect(screen.getByRole('heading', { name: /소개/ })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /API 호출/ })).not.toBeInTheDocument()
  })

  it('한 화면에 한 절만 있다', () => {
    renderAt('/guide/api')

    expect(screen.getByRole('heading', { name: /API 호출/ })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /소개/ })).not.toBeInTheDocument()
  })

  it('목차에서 절을 고르면 그 절로 바뀐다', async () => {
    renderAt('/guide')
    const toc = screen.getByRole('navigation', { name: tr('guide.page.tocLabel') })

    await userEvent.click(within(toc).getByRole('link', { name: /비교/ }))

    expect(screen.getByRole('heading', { name: 'History' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /소개/ })).not.toBeInTheDocument()
  })

  it('절을 안 적었을 때도 첫 절이 현재 항목으로 표시된다', () => {
    renderAt('/guide')
    const toc = screen.getByRole('navigation', { name: tr('guide.page.tocLabel') })

    expect(within(toc).getByRole('link', { current: 'page' })).toHaveAttribute(
      'href',
      '/guide/about',
    )
  })

  it('열린 절은 목차에서 현재 항목으로 표시된다', () => {
    renderAt('/guide/results')
    const toc = screen.getByRole('navigation', { name: tr('guide.page.tocLabel') })

    expect(within(toc).getByRole('link', { current: 'page' })).toHaveAttribute(
      'href',
      '/guide/results',
    )
  })

  it('없는 절을 적으면 첫 절로 받는다', () => {
    renderAt('/guide/no-such-section')

    expect(screen.getByRole('heading', { name: /소개/ })).toBeInTheDocument()
  })

  it('md 의 링크가 앱 안쪽 경로로 렌더된다', () => {
    renderAt('/guide/users')

    expect(screen.getAllByRole('link', { name: 'Experiments' })[0]).toHaveAttribute(
      'href',
      '/experiments',
    )
  })

  it('```cycle 블록은 반복 순서로 렌더된다', () => {
    renderAt('/guide')
    const flow = screen.getByRole('list', { name: tr('guide.page.cycleLabel') })

    expect(
      within(flow)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(['1로컬에서 코드 수정', '2commit', '3Studio에서 commit 선택과 실행', '4결과 분석'])
  })

  it('문장마다 줄이 나뉘어 보인다', () => {
    const { container } = renderAt('/guide')

    expect(container.querySelectorAll('p br').length).toBeGreaterThan(0)
  })

  it('코드 블록 안에는 줄바꿈을 넣지 않는다', () => {
    const { container } = renderAt('/guide/api')

    expect(container.querySelectorAll('pre br')).toHaveLength(0)
  })

  it('백엔드가 내주는 경로는 SPA 이동이 아니라 새 탭으로 연다', () => {
    renderAt('/guide/api')

    const docs = screen.getByRole('link', { name: '/docs' })

    expect(docs).toHaveAttribute('href', '/docs')
    expect(docs).toHaveAttribute('target', '_blank')
  })

  it('shows the English screenshot on a Korean page at the URL the app serves', () => {
    renderAt('/guide/user-settings')

    const image = screen.getByRole('img', { name: 'User Settings' })

    expect(image.getAttribute('src')).not.toBe('../en/images/user-settings.png')
    expect(image.getAttribute('src')).toContain('/en/images/user-settings.png')
  })

  it('직접 연 가이드의 Back 은 Experiments 로 간다', async () => {
    renderAt('/guide/results')
    await userEvent.click(screen.getByRole('link', { name: 'Back' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/experiments')
  })

  it('test_theme_button_top_right', () => {
    renderAt('/guide')
    const header = screen.getByRole('banner')
    expect(
      within(header).getByRole('button', { name: /Switch to (dark|light) mode/ }),
    ).toBeInTheDocument()
  })

  it('puts the language menu next to the theme button in the header', () => {
    renderAt('/guide')
    const header = screen.getByRole('banner')
    const theme = within(header).getByRole('button', { name: /Switch to (dark|light) mode/ })
    const language = within(header).getByRole('button', {
      name: tr('common.languageMenu.current', { code: 'KO', language: '한국어' }),
    })

    expect(theme.nextElementSibling).toBe(language)
  })

  it('keeps the open section when the language is switched from the header menu', async () => {
    renderAt('/guide/start')
    const header = screen.getByRole('banner')

    await userEvent.click(
      within(header).getByRole('button', {
        name: tr('common.languageMenu.current', { code: 'KO', language: '한국어' }),
      }),
    )
    await userEvent.click(screen.getByRole('menuitemradio', { name: 'English' }))

    expect(screen.getByRole('heading', { name: /Getting started/ })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /시작하기/ })).not.toBeInTheDocument()
    const toc = screen.getByRole('navigation', { name: 'Guide contents' })
    expect(within(toc).getByRole('link', { current: 'page' })).toHaveAttribute(
      'href',
      '/guide/start',
    )
    expect(screen.getByRole('heading', { name: 'Sign-in and API-Keys' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Create a Taskset' })).toBeInTheDocument()
    expect(localStorage.getItem('studio-language')).toBe('en')
    await userEvent.click(screen.getByRole('link', { name: 'Back' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/experiments')
  })

  it('shows the English guide when the screen language is English', async () => {
    await i18n.changeLanguage('en')
    renderAt('/guide/start')

    expect(screen.getByRole('heading', { name: /Getting started/ })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Sign-in and API-Keys' })).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: '로그인 및 API key 등록' }),
    ).not.toBeInTheDocument()
  })

  it('shows the Korean guide when the screen language is Korean', () => {
    renderAt('/guide/start')

    expect(screen.getByRole('heading', { name: /시작하기/ })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /Getting started/ })).not.toBeInTheDocument()
  })

  it('switches the body when the language changes on an open section', async () => {
    renderAt('/guide/start')

    await act(() => i18n.changeLanguage('en'))

    expect(screen.getByRole('heading', { name: /Getting started/ })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /시작하기/ })).not.toBeInTheDocument()
    const toc = screen.getByRole('navigation', { name: 'Guide contents' })
    const current = within(toc).getByRole('link', { current: 'page' })
    expect(current).toHaveTextContent('Getting started')
    expect(current).toHaveAttribute('href', '/guide/start')
    expect(screen.getByRole('heading', { name: 'Sign-in and API-Keys' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Create a Taskset' })).toBeInTheDocument()
  })
})
