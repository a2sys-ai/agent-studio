import { ChevronLeft, ChevronRight, ExternalLink, Play } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { type Components, type ExtraProps } from 'react-markdown'
import { useTranslation } from 'react-i18next'
import { Link, useParams } from 'react-router'

import { GUIDE_PATH, HOME_PATH } from '@/app/screens'
import type { Language } from '@/i18n'
import { LanguageMenu } from '@/components/LanguageMenu'
import { ThemeToggle } from '@/components/ThemeToggle'
import { Button } from '@/components/ui/button'
import { MarkdownBody } from '@/components/MarkdownBody'
import { PageHeader } from '@/components/PageHeader'
import {
  GUIDE_SECTIONS,
  guideImageUrl,
  guideTree,
  type GuideNode,
  SERVER_PATHS,
  youtubeVideoId,
} from '@/routes/guide/sections'
import { cn } from '@/lib/utils'

/**
 * md 가 쓸 수 있는 마크업만 갈아 끼운다. 앱 안쪽 링크는 SPA 이동이어야 하고,
 * blockquote 는 눈에 걸리는 상자여야 한다 — md 에 상자 문법이 없어 이 자리가 그 몫이다.
 */
const COMPONENTS: Components = {
  a({ node, href, children }) {
    // A thumbnail linking to a YouTube video plays the video here. The md keeps the plain link,
    // so GitHub still shows the thumbnail.
    const videoId = youtubeVideoId(href)
    const thumbnail = videoId ? onlyImage(node) : null
    if (videoId && href && thumbnail) {
      return <GuideVideo id={videoId} href={href} {...thumbnail} />
    }
    // Swagger 처럼 백엔드가 내주는 경로는 SPA 이동이 아니라 실제 이동이어야 한다.
    if (href && SERVER_PATHS.includes(href)) {
      return (
        <a href={href} target="_blank" rel="noreferrer">
          {children}
        </a>
      )
    }
    if (href?.startsWith('/')) {
      return (
        <Link to={href} className="font-semibold text-primary no-underline hover:underline">
          {children}
        </Link>
      )
    }
    return (
      <a href={href} target="_blank" rel="noreferrer">
        {children}
      </a>
    )
  },
  /**
   * ```steps 와 ```cycle 만 걸러 단계 흐름으로 그린다. cycle 은 마지막에서 처음으로
   * 돌아오는 길을 하나 더 그린다. 그 밖의 코드 블록은 그대로 둔다.
   */
  pre({ node, children, ...rest }) {
    const block = node?.children[0]
    if (block?.type === 'element' && block.tagName === 'code') {
      const names = block.properties.className
      const text = block.children[0]
      const flow = Array.isArray(names) && text?.type === 'text'
      if (flow && names.includes('language-steps')) {
        return <StepFlow steps={text.value.trim().split('\n').filter(Boolean)} />
      }
      if (flow && names.includes('language-cycle')) {
        return <CycleFlow steps={text.value.trim().split('\n').filter(Boolean)} />
      }
    }
    return <pre {...rest}>{children}</pre>
  },
  // Screenshots are written relative to the md file; the app serves them at another URL.
  img({ src, alt }) {
    return <GuideImage src={src} alt={alt} />
  },
  blockquote({ children }) {
    return (
      <blockquote className="my-4 rounded-r-lg border-y-0 border-r-0 border-l-3 border-primary bg-panel-2 px-4 py-0.5 text-foreground not-italic [&>p]:my-2.5 [&>p:first-of-type]:before:content-none [&>p:last-of-type]:after:content-none">
        {children}
      </blockquote>
    )
  },
}

/** Each language has its own screenshots, taken with the screen in that language. */
function GuideImage({ src, alt, className }: { src?: string; alt?: string; className?: string }) {
  const { i18n } = useTranslation()
  const language = i18n.resolvedLanguage as Language
  return (
    <img
      src={typeof src === 'string' ? guideImageUrl(src, language) : src}
      alt={alt}
      className={className}
    />
  )
}

/** The image of a link whose only content is one image, such as `[![alt](src)](href)`. */
function onlyImage(node: ExtraProps['node']) {
  const content = (node?.children ?? []).filter(
    (child) => !(child.type === 'text' && child.value.trim() === ''),
  )
  const image = content[0]
  if (content.length !== 1 || image.type !== 'element' || image.tagName !== 'img') return null
  const { src, alt } = image.properties
  return typeof src === 'string' ? { src, alt: typeof alt === 'string' ? alt : '' } : null
}

/**
 * A YouTube video shown as its thumbnail. Nothing loads from YouTube until the reader plays it;
 * then the player takes the thumbnail's place at the same width. The link under it opens the
 * video on YouTube, for an install that cannot reach YouTube from inside the page.
 */
function GuideVideo({
  id,
  href,
  src,
  alt,
}: {
  id: string
  href: string
  src: string
  alt: string
}) {
  const { t } = useTranslation()
  const [playing, setPlaying] = useState(false)
  const [width, setWidth] = useState<number>()
  const thumbnail = useRef<HTMLButtonElement>(null)
  const player = useRef<HTMLIFrameElement>(null)

  useEffect(() => {
    // The button that had focus is gone; keyboard readers carry on in the player.
    if (playing) player.current?.focus()
  }, [playing])

  function play() {
    setWidth(thumbnail.current?.getBoundingClientRect().width || undefined)
    setPlaying(true)
  }

  return (
    <span className="not-prose my-6 block">
      {playing ? (
        <iframe
          ref={player}
          src={`https://www.youtube-nocookie.com/embed/${id}?autoplay=1`}
          title={alt}
          allow="autoplay; encrypted-media; picture-in-picture; fullscreen"
          allowFullScreen
          referrerPolicy="strict-origin-when-cross-origin"
          style={width ? { width } : undefined}
          className="block aspect-video w-full max-w-full rounded-lg border-0"
        />
      ) : (
        <button
          ref={thumbnail}
          type="button"
          onClick={play}
          aria-label={t('guide.video.play', { title: alt })}
          className="group relative block w-fit max-w-full cursor-pointer rounded-lg focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <GuideImage src={src} alt="" className="block max-w-full rounded-lg" />
          <span aria-hidden className="absolute inset-0 grid place-items-center">
            <span className="grid size-14 place-items-center rounded-full bg-primary text-primary-foreground shadow-md transition-transform group-hover:scale-105">
              <Play className="size-6 fill-current" />
            </span>
          </span>
        </button>
      )}
      <a
        href={href}
        target="_blank"
        rel="noreferrer"
        className="mt-1.5 flex w-fit items-center gap-1 text-[12px] font-medium text-muted-foreground no-underline hover:text-foreground hover:underline"
      >
        <ExternalLink aria-hidden className="size-3" />
        {t('guide.video.openOnYouTube')}
      </a>
    </span>
  )
}

/** 번호가 붙은 단계 하나. 흐름과 순환이 같은 모습을 쓴다. */
function Step({ label, number }: { label: string; number: number }) {
  return (
    <span className="flex items-center gap-2 rounded-lg border bg-panel-2 py-2 pr-3.5 pl-2.5">
      <span className="grid size-5 shrink-0 place-items-center rounded-full bg-primary font-mono text-[11px] font-semibold text-primary-foreground">
        {number}
      </span>
      <span className="text-[13px] font-semibold text-foreground">{label}</span>
    </span>
  )
}

/** 한 줄이 한 단계다. 순서가 뜻을 지므로 ol 로 두고 화살표는 장식으로 둔다. */
function StepFlow({ steps }: { steps: string[] }) {
  const { t } = useTranslation()
  return (
    <ol
      aria-label={t('guide.page.stepsLabel')}
      className="my-4 flex list-none flex-wrap items-center gap-2 p-0"
    >
      {steps.map((step, index) => (
        <li key={step} className="my-0 flex items-center gap-2 ps-0">
          <Step label={step} number={index + 1} />
          {index < steps.length - 1 && (
            <ChevronRight aria-hidden className="size-4 shrink-0 text-subtle" />
          )}
        </li>
      ))}
    </ol>
  )
}

/** 시계 방향으로 도는 고리. 방향은 이 그림이 말하고 단계 순서는 ol 이 말한다. */
function CycleRing() {
  return (
    <svg viewBox="0 0 100 100" aria-hidden className="size-24 text-primary">
      <circle
        cx="50"
        cy="50"
        r="34"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeOpacity="0.4"
      />
      {[0, 90, 180, 270].map((angle) => (
        <path
          key={angle}
          d="M 56 16 L 47 11.5 L 47 20.5 Z"
          fill="currentColor"
          transform={`rotate(${angle} 50 50)`}
        />
      ))}
    </svg>
  )
}

/** 고리를 둘러 동서남북에 앉는 자리. 배열 순서가 시계 방향이다. */
const CYCLE_CELLS = [
  'col-start-2 row-start-1',
  'col-start-3 row-start-2',
  'col-start-2 row-start-3',
  'col-start-1 row-start-2',
]

/**
 * 네 단계 순환. 한 줄로 늘어놓고 돌아오는 선을 그으면 흐름과 구분되지 않아 고리로 그린다.
 * 네 단계가 아닌 블록은 고리에 놓을 자리가 없으므로 흐름으로 물러선다.
 */
function CycleFlow({ steps }: { steps: string[] }) {
  const { t } = useTranslation()
  if (steps.length !== 4) return <StepFlow steps={steps} />

  return (
    <div className="my-4 grid w-fit grid-cols-[auto_auto_auto] items-center justify-items-center gap-x-4 gap-y-3">
      <ol aria-label={t('guide.page.cycleLabel')} className="contents">
        {steps.map((step, index) => (
          <li key={step} className={cn('my-0 max-w-60 ps-0', CYCLE_CELLS[index])}>
            <Step label={step} number={index + 1} />
          </li>
        ))}
      </ol>
      <div className="col-start-2 row-start-2">
        <CycleRing />
      </div>
    </div>
  )
}

/** The table of contents tree of each screen language's guide. */
const TOC: Record<Language, GuideNode[]> = {
  en: guideTree(GUIDE_SECTIONS.en),
  ko: guideTree(GUIDE_SECTIONS.ko),
}

/** One level of the table of contents. A section's children nest in its own list item. */
function TocList({
  items,
  currentId,
  nested = false,
}: {
  items: GuideNode[]
  currentId: string
  nested?: boolean
}) {
  return (
    <ol className={cn('flex flex-col gap-px', nested && 'mt-px ps-4')}>
      {items.map((item) => (
        <li key={item.id}>
          <Link
            to={`${GUIDE_PATH}/${item.id}`}
            // 활성 판정을 이 화면이 직접 한다. `/guide` 에서 열리는 첫 절은 주소가 달라
            // NavLink 의 isActive 가 거짓이고, 그러면 넘긴 aria-current 가 버려진다.
            aria-current={item.id === currentId ? 'page' : undefined}
            className={cn(
              'flex items-baseline gap-2.5 rounded-md px-2 py-1.5 text-[13px] font-medium text-muted-foreground hover:bg-accent hover:text-foreground',
              item.id === currentId && 'bg-primary-weak font-semibold text-primary',
            )}
          >
            <span className="font-mono text-[11px] text-subtle">{item.number}</span>
            {item.title}
          </Link>
          {item.children.length > 0 && (
            <TocList items={item.children} currentId={currentId} nested />
          )}
        </li>
      ))}
    </ol>
  )
}

export function GuidePage() {
  const { t, i18n } = useTranslation()
  const language = i18n.resolvedLanguage as Language
  const sections = GUIDE_SECTIONS[language]
  const { section } = useParams()
  // 목차가 만드는 링크만 이 화면에 닿는다. 손으로 적은 주소는 첫 절로 받는다.
  const current = sections.find((item) => item.id === section) ?? sections[0]

  return (
    // 사이드바가 없는 화면이라 여백과 폭을 이 판이 직접 잡는다.
    <div className="mx-auto w-full max-w-5xl px-7 py-5.5 max-md:px-4">
      <Button asChild variant="outline" size="sm" className="mb-3">
        <Link to={HOME_PATH}>
          <ChevronLeft /> Back
        </Link>
      </Button>
      <PageHeader
        eyebrow="Admin · Guide"
        title="User Guide"
        description={t('guide.page.description')}
        // Same pair and order as the top bar. The section stays open when the language changes.
        actions={
          <>
            <ThemeToggle />
            <LanguageMenu />
          </>
        }
      />

      <div className="grid gap-x-9 gap-y-6 lg:grid-cols-[184px_minmax(0,1fr)]">
        <nav aria-label={t('guide.page.tocLabel')} className="lg:sticky lg:top-5 lg:self-start">
          <p className="mb-1.5 px-2 text-[10.5px] font-semibold tracking-[0.09em] text-subtle uppercase">
            {t('guide.page.toc')}
          </p>
          <TocList items={TOC[language]} currentId={current.id} />
        </nav>

        <section className="min-w-0">
          <h2 className="mb-3 flex items-baseline gap-2.5 text-[19px] font-semibold tracking-tight">
            <span className="font-mono text-[13px] text-primary">{current.number}</span>
            {current.title}
          </h2>
          <MarkdownBody components={COMPONENTS}>{current.body}</MarkdownBody>
        </section>
      </div>
    </div>
  )
}
