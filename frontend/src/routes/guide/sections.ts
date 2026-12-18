/**
 * md 파일 하나가 절 하나다. 순서·제목·anchor 가 모두 파일에서 나오므로 문구를 고치는 일이
 * 코드를 고치는 일이 되지 않는다.
 */

import type { Language } from '@/i18n'

import PARENT_OF from '../../../../docs/guide/parents.json'

/** Each screen language has its own folder, `docs/guide/<language>`, with the same file names. */
const GUIDE_DIR = '../../../../docs/guide'

const FILES = import.meta.glob('../../../../docs/guide/*/*.md', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

/** Screenshots that guide pages reference as `images/<file>`, mapped to the URLs Vite serves. */
const IMAGES = import.meta.glob('../../../../docs/guide/*/images/*.png', {
  query: '?url',
  import: 'default',
  eager: true,
}) as Record<string, string>

/**
 * Where each section sits in the table of contents: section id → its parent's section id.
 * Sections not listed sit at the top. It is keyed by id, not title, so every language's guide,
 * which uses the same file names, gets the same tree. The order stays the file order.
 */
const PARENTS: Record<string, string> = PARENT_OF

/**
 * Resolves a src written relative to the md file so it also shows on GitHub, such as
 * `images/users.png` or the Korean pages' `../en/images/users.png`, to the URL the app serves.
 * Any other src, including an absolute path or a URL with a scheme, is returned unchanged.
 */
export function guideImageUrl(src: string, language: Language) {
  if (/^([a-z][a-z\d+.-]*:|\/)/i.test(src)) return src
  const parts: string[] = [language]
  for (const part of src.split('/')) {
    if (part === '..') {
      if (parts.length === 0) return src
      parts.pop()
    } else if (part !== '.' && part !== '') parts.push(part)
  }
  return IMAGES[`${GUIDE_DIR}/${parts.join('/')}`] ?? src
}

/** A YouTube video id is 11 letters, digits, `-` or `_`. */
const YOUTUBE_ID = /^[\w-]{11}$/

/**
 * The video id of a YouTube watch link, `youtube.com/watch?v=<id>` or `youtu.be/<id>`, or null
 * for any other href. The guide plays these in place instead of leaving the app.
 */
export function youtubeVideoId(href: string | undefined): string | null {
  let url: URL
  try {
    url = new URL(href ?? '')
  } catch {
    return null
  }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') return null
  const host = url.hostname.replace(/^(www|m)\./, '')
  const id =
    host === 'youtube.com' && url.pathname === '/watch'
      ? url.searchParams.get('v')
      : host === 'youtu.be'
        ? url.pathname.slice(1)
        : null
  return id && YOUTUBE_ID.test(id) ? id : null
}

/**
 * 백엔드가 직접 내주는 경로. SPA 라우팅에 태우면 catch-all 이 받아 404 가 되고,
 * 내부 링크 대조 테스트도 `SCREENS` 에 없다고 잡는다.
 */
export const SERVER_PATHS = ['/docs']

export type GuideSection = {
  /** 목차 링크와 본문 anchor 가 쓰는 값 */
  id: string
  /** 목차 왼쪽에 붙는 두 자리 번호 */
  number: string
  title: string
  /** 제목 줄을 뗀 본문 */
  body: string
  /** The id of the section this one sits under in the table of contents, or null at the top. */
  parent: string | null
}

/** A section with the sections that sit under it, in file order. */
export type GuideNode = GuideSection & { children: GuideNode[] }

/** `docs/guide/ko/01-start.md` → `start`. 파일명의 번호는 순서를 정하는 데만 쓴다. */
function idOf(path: string) {
  return path.replace(/^.*\/\d+-/, '').replace(/\.md$/, '')
}

/**
 * 문장마다 줄을 나눈 md 를 화면에서도 그렇게 보이게 한다. markdown 은 줄바꿈 하나를
 * 공백으로 접어 한 문단으로 만들므로, 이어지는 산문 줄 끝에 hard break 를 붙인다.
 */
function hardBreaks(body: string) {
  const lines = body.split('\n')
  let fenced = false

  return lines
    .map((line, index) => {
      if (line.startsWith('```')) {
        fenced = !fenced
        return line
      }
      if (fenced) return line

      const next = lines[index + 1] ?? ''
      const joins = line.trim() !== '' && next.trim() !== ''
      // 표와 코드 블록 경계는 markdown 이 이미 줄로 다룬다. 목록 항목도 항목마다 줄이다.
      const prose = !line.startsWith('|') && !next.startsWith('|') && !next.startsWith('```')

      return joins && prose ? `${line}  ` : line
    })
    .join('\n')
}

function parse(path: string, raw: string, index: number): GuideSection {
  const [heading, ...rest] = raw.split('\n')
  return {
    id: idOf(path),
    number: String(index + 1).padStart(2, '0'),
    title: heading.replace(/^#\s*/, '').trim(),
    body: hardBreaks(rest.join('\n').trim()),
    parent: PARENTS[idOf(path)] ?? null,
  }
}

/** 파일명 순이다. 번호를 붙여 두는 이유가 이 정렬이다. */
function sectionsOf(language: Language): GuideSection[] {
  const folder = `${GUIDE_DIR}/${language}/`
  return Object.keys(FILES)
    .filter((path) => path.startsWith(folder))
    .sort()
    .map((path, index) => parse(path, FILES[path], index))
}

/** The guide in each screen language. The section ids match, so a link opens the same section. */
export const GUIDE_SECTIONS: Record<Language, GuideSection[]> = {
  en: sectionsOf('en'),
  ko: sectionsOf('ko'),
}

/**
 * Builds the table of contents tree from the flat list. A parent must come earlier in file
 * order, so a wrong id or a loop in parents.json cannot hide a section: it goes to the top
 * and still shows. The tests catch the wrong entry.
 */
export function guideTree(sections: GuideSection[]): GuideNode[] {
  const placed = new Map<string, GuideNode>()
  const roots: GuideNode[] = []

  for (const section of sections) {
    const node: GuideNode = { ...section, children: [] }
    const parent = section.parent ? placed.get(section.parent) : undefined
    ;(parent ? parent.children : roots).push(node)
    placed.set(node.id, node)
  }
  return roots
}
