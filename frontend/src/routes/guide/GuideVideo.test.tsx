import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import { GuidePage } from '@/routes/guide/GuidePage'
import { tr } from '@/test/tr'

/** A section of its own, so the test does not depend on which videos the guide links today. */
const BODY = vi.hoisted(() =>
  [
    '[![Video: First run](images/video-first-run.png)](https://www.youtube.com/watch?v=mnO2LuFq9F8)',
    '',
    '[![Short link](images/short.png)](https://youtu.be/rFOreo8x28c)',
    '',
    '[![Elsewhere](images/elsewhere.png)](https://example.com/watch?v=mnO2LuFq9F8)',
  ].join('\n'),
)

vi.mock('@/routes/guide/sections', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/routes/guide/sections')>()
  const section = { id: 'video', number: '01', title: 'Video', body: BODY, parent: null }
  return {
    ...actual,
    GUIDE_SECTIONS: { en: [section], ko: [section] },
  }
})

function renderGuide() {
  return render(
    <MemoryRouter initialEntries={['/guide/video']}>
      <Routes>
        <Route path="/guide/:section?" element={<GuidePage />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('YouTube videos in the guide', () => {
  it('shows a YouTube thumbnail link as a play button and loads nothing from YouTube', () => {
    const { container } = renderGuide()

    const play = screen.getByRole('button', {
      name: tr('guide.video.play', { title: 'Video: First run' }),
    })

    expect(play.querySelector('img')?.getAttribute('src')).toContain('video-first-run.png')
    expect(container.querySelector('iframe')).toBeNull()
    expect(
      screen.getAllByRole('link', { name: tr('guide.video.openOnYouTube') })[0],
    ).toHaveAttribute('href', 'https://www.youtube.com/watch?v=mnO2LuFq9F8')
  })

  it('swaps the thumbnail for the privacy-enhanced player when it is played', async () => {
    renderGuide()
    const play = screen.getByRole('button', {
      name: tr('guide.video.play', { title: 'Video: First run' }),
    })

    await userEvent.click(play)

    const player = screen.getByTitle('Video: First run')
    expect(player.tagName).toBe('IFRAME')
    expect(player).toHaveAttribute(
      'src',
      'https://www.youtube-nocookie.com/embed/mnO2LuFq9F8?autoplay=1',
    )
    expect(player).toHaveAttribute('referrerpolicy', 'strict-origin-when-cross-origin')
    expect(player).toHaveAttribute('allowfullscreen')
    expect(play).not.toBeInTheDocument()
    expect(player).toHaveFocus()
    // The other video stays a thumbnail.
    expect(
      screen.getByRole('button', { name: tr('guide.video.play', { title: 'Short link' }) }),
    ).toBeInTheDocument()
  })

  it('plays from the keyboard', async () => {
    renderGuide()
    const play = screen.getByRole('button', {
      name: tr('guide.video.play', { title: 'Short link' }),
    })
    play.focus()

    await userEvent.keyboard(' ')

    expect(screen.getByTitle('Short link')).toHaveAttribute(
      'src',
      'https://www.youtube-nocookie.com/embed/rFOreo8x28c?autoplay=1',
    )
  })

  it('leaves an image link to another site as a plain link', () => {
    renderGuide()

    const link = screen.getByRole('link', { name: 'Elsewhere' })

    expect(link).toHaveAttribute('href', 'https://example.com/watch?v=mnO2LuFq9F8')
    expect(link).toHaveAttribute('target', '_blank')
    expect(screen.queryByRole('button', { name: /Elsewhere/ })).not.toBeInTheDocument()
  })
})
