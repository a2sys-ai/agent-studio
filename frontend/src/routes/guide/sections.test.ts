import { describe, expect, it } from 'vitest'

import PARENT_OF from '../../../../docs/guide/parents.json'

import { SCREENS } from '@/app/screens'
import {
  GUIDE_SECTIONS,
  guideImageUrl,
  guideTree,
  type GuideNode,
  SERVER_PATHS,
  youtubeVideoId,
} from '@/routes/guide/sections'

/** 본문이 가리키는 앱 내부 경로. `[Runs](/runs)` 의 괄호 안이다. */
function linksOf(body: string) {
  return [...body.matchAll(/]\((\/[^)\s]*)\)/g)].map((match) => match[1])
}

describe('GUIDE_SECTIONS', () => {
  it('목차 14절을 파일 순서대로 담는다', () => {
    expect(GUIDE_SECTIONS.ko.map((section) => section.title)).toEqual([
      '소개',
      '시작하기',
      'GYM',
      'Experiments',
      'Agent 등록',
      '실행',
      '결과 분석',
      'Fork',
      '결과 비교',
      'Datasets',
      'Settings',
      'User Settings',
      'Users',
      'API 호출',
    ])
  })

  it('keeps the section ids that other pages already link to', () => {
    const ids = GUIDE_SECTIONS.ko.map((section) => section.id)

    expect(ids).toEqual(
      expect.arrayContaining([
        'about',
        'start',
        'agent',
        'experiment',
        'runs',
        'results',
        'compare',
        'api',
      ]),
    )
  })

  it('번호는 두 자리로 붙는다', () => {
    expect(GUIDE_SECTIONS.ko.map((section) => section.number)).toEqual([
      '01',
      '02',
      '03',
      '04',
      '05',
      '06',
      '07',
      '08',
      '09',
      '10',
      '11',
      '12',
      '13',
      '14',
    ])
  })

  it('gives the English guide the same section ids in the same order, so switching language keeps the anchor', () => {
    expect(GUIDE_SECTIONS.en.map((section) => section.id)).toEqual(
      GUIDE_SECTIONS.ko.map((section) => section.id),
    )
  })

  it('anchor id 가 겹치지 않는다', () => {
    const ids = GUIDE_SECTIONS.ko.map((section) => section.id)

    expect(new Set(ids).size).toBe(ids.length)
  })

  it('절 제목 줄은 본문에서 빠진다. 화면이 번호와 함께 따로 그린다', () => {
    for (const section of GUIDE_SECTIONS.ko) {
      expect(section.body).not.toMatch(/^# /)
    }
  })

  /**
   * 첫 줄을 조건 없이 떼어 제목으로 쓰므로, `# ` 이 없는 파일은 본문 첫 문장이 제목 자리에
   * 앉고 본문에서 사라진다. 코드를 모르는 사람이 md 를 고치는 것이 전제라 CI 에서 걸린다.
   */
  it('모든 md 가 h1 으로 시작한다', () => {
    const raws = import.meta.glob('../../../../docs/guide/*/*.md', {
      query: '?raw',
      import: 'default',
      eager: true,
    }) as Record<string, string>

    for (const [path, raw] of Object.entries(raws)) {
      expect(raw, path).toMatch(/^# \S/)
    }
  })
})

/** The tree as titles, with each parent's children in a nested array after it. */
function outline(nodes: GuideNode[]): unknown[] {
  return nodes.flatMap((node) =>
    node.children.length > 0 ? [node.title, outline(node.children)] : [node.title],
  )
}

function flatten(nodes: GuideNode[]): GuideNode[] {
  return nodes.flatMap((node) => [node, ...flatten(node.children)])
}

describe('guideTree', () => {
  it('nests the sections like the tabs of the reference guide', () => {
    expect(outline(guideTree(GUIDE_SECTIONS.ko))).toEqual([
      '소개',
      '시작하기',
      'GYM',
      ['Experiments', ['Agent 등록', '실행', '결과 분석', 'Fork', '결과 비교'], 'Datasets'],
      'Settings',
      ['User Settings', 'Users'],
      'API 호출',
    ])
  })

  it('reads top to bottom in file order, so the numbers run in sequence', () => {
    expect(flatten(guideTree(GUIDE_SECTIONS.ko)).map((node) => node.number)).toEqual(
      GUIDE_SECTIONS.ko.map((section) => section.number),
    )
  })

  it('keeps the section ids the flat list had, so links into the guide still open', () => {
    expect(flatten(guideTree(GUIDE_SECTIONS.ko)).map((node) => node.id)).toEqual([
      'about',
      'start',
      'gym',
      'experiment',
      'agent',
      'runs',
      'results',
      'fork',
      'compare',
      'datasets',
      'settings',
      'user-settings',
      'users',
      'api',
    ])
  })

  it('gives the English guide the same tree as the Korean one', () => {
    const shape = (nodes: GuideNode[]): unknown[] =>
      nodes.map((node) => [node.id, shape(node.children)])

    expect(shape(guideTree(GUIDE_SECTIONS.en))).toEqual(shape(guideTree(GUIDE_SECTIONS.ko)))
  })

  it('every entry in docs/guide/parents.json names sections, parent before child', () => {
    const ids = GUIDE_SECTIONS.ko.map((section) => section.id)
    const wrong = Object.entries(PARENT_OF).filter(
      ([child, parent]) =>
        !ids.includes(child) ||
        ids.indexOf(parent) < 0 ||
        ids.indexOf(parent) >= ids.indexOf(child),
    )

    expect(Object.keys(PARENT_OF).length).toBeGreaterThan(0)
    expect(wrong).toEqual([])
  })

  it('shows a section at the top when its parent is missing or comes after it', () => {
    // about points at itself, start at an id that does not exist, gym and experiment loop.
    const parents = ['about', 'nowhere', 'experiment', 'gym']
    const sections = GUIDE_SECTIONS.ko.slice(0, 4).map((section, index) => ({
      ...section,
      parent: parents[index],
    }))

    expect(outline(guideTree(sections))).toEqual(['소개', '시작하기', 'GYM', ['Experiments']])
  })
})

describe('screenshots in the guide', () => {
  it('every image a Korean page references resolves to docs/guide/en/images', () => {
    const sources = GUIDE_SECTIONS.ko.flatMap((section) =>
      [...section.body.matchAll(/!\[[^\]]*]\(([^)\s]+)\)/g)].map((match) => match[1]),
    )

    expect(sources.length).toBeGreaterThan(0)
    expect(sources.filter((src) => !src.startsWith('../en/images/'))).toEqual([])
    expect(sources.filter((src) => guideImageUrl(src, 'ko') === src)).toEqual([])
  })

  it('resolves a Korean page image to the same URL as the English page image', () => {
    const english = guideImageUrl('images/user-settings.png', 'en')

    expect(english).not.toBe('images/user-settings.png')
    expect(guideImageUrl('../en/images/user-settings.png', 'ko')).toBe(english)
  })

  it('returns a src that is not a guide screenshot unchanged', () => {
    expect(guideImageUrl('images/missing.png', 'en')).toBe('images/missing.png')
    expect(guideImageUrl('https://example.com/a.png', 'ko')).toBe('https://example.com/a.png')
    expect(guideImageUrl('https://example.com:99999/a.png', 'ko')).toBe(
      'https://example.com:99999/a.png',
    )
  })

  it('keeps a relative path that climbs out of docs/guide', () => {
    const outside = '../en/images/../../../en/images/user-settings.png'

    expect(guideImageUrl(outside, 'ko')).toBe(outside)
  })

  it('keeps an external URL whose path matches a guide screenshot', () => {
    const external = 'https://example.com/en/images/user-settings.png'

    expect(guideImageUrl(external, 'en')).toBe(external)
    expect(guideImageUrl('//example.com/en/images/user-settings.png', 'ko')).toBe(
      '//example.com/en/images/user-settings.png',
    )
  })
})

describe('screenshots in the English guide', () => {
  it('every image an English page references exists under docs/guide/en/images', () => {
    const sources = GUIDE_SECTIONS.en.flatMap((section) =>
      [...section.body.matchAll(/!\[[^\]]*]\(([^)\s]+)\)/g)].map((match) => match[1]),
    )

    expect(sources.length).toBeGreaterThan(0)
    expect(sources.filter((src) => guideImageUrl(src, 'en') === src)).toEqual([])
  })
})

describe('가이드 안의 내부 링크', () => {
  // Both languages link to the same screens.
  const ALL_SECTIONS = [...GUIDE_SECTIONS.ko, ...GUIDE_SECTIONS.en]

  /** 파라미터가 든 경로는 가이드가 가리킬 수 없다. 문맥에서만 열리는 서브뷰다. */
  const targets = [
    ...SCREENS.map((screen) => screen.path).filter((path) => !path.includes(':')),
    ...SERVER_PATHS,
  ]

  it('전부 SCREENS 의 경로다', () => {
    const links = ALL_SECTIONS.flatMap((section) => linksOf(section.body))

    expect(links.length).toBeGreaterThan(0)
    expect([...new Set(links)].filter((link) => !targets.includes(link))).toEqual([])
  })

  it('아직 내용이 없는 화면은 가리키지 않는다', () => {
    const unready = SCREENS.filter((screen) => !screen.ready).map((screen) => screen.path)
    const links = ALL_SECTIONS.flatMap((section) => linksOf(section.body))

    expect(links.filter((link) => unready.includes(link))).toEqual([])
  })
})

describe('youtubeVideoId', () => {
  it('reads the id of a youtube.com watch link and a youtu.be link', () => {
    expect(youtubeVideoId('https://www.youtube.com/watch?v=mnO2LuFq9F8')).toBe('mnO2LuFq9F8')
    expect(youtubeVideoId('https://youtube.com/watch?v=-GWBkOnYVr4&t=30s')).toBe('-GWBkOnYVr4')
    expect(youtubeVideoId('https://m.youtube.com/watch?v=_7yL2xyxr9M')).toBe('_7yL2xyxr9M')
    expect(youtubeVideoId('https://youtu.be/rFOreo8x28c')).toBe('rFOreo8x28c')
  })

  it('returns null for any other link', () => {
    expect(youtubeVideoId(undefined)).toBeNull()
    expect(youtubeVideoId('/experiments')).toBeNull()
    expect(youtubeVideoId('https://example.com/watch?v=mnO2LuFq9F8')).toBeNull()
    expect(youtubeVideoId('https://www.youtube.com/channel/mnO2LuFq9F8')).toBeNull()
    expect(youtubeVideoId('https://www.youtube.com/watch?v=short')).toBeNull()
    expect(youtubeVideoId('https://www.youtube.com/watch?v=<script>12')).toBeNull()
    expect(youtubeVideoId('javascript:alert(1)//youtu.be/mnO2LuFq9F8')).toBeNull()
  })
})
