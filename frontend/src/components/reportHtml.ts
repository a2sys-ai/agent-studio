import rehypeRaw from 'rehype-raw'
import rehypeSanitize, { defaultSchema, type Options as SanitizeSchema } from 'rehype-sanitize'
import type { Options } from 'react-markdown'

/**
 * Rehype step for reports that mix HTML into Markdown: keeps tables, details, links and SVG,
 * strips scripts, styles, iframes, images, forms, and on* and style attributes.
 */

const SVG_TAGS = [
  'svg',
  'g',
  'rect',
  'circle',
  'ellipse',
  'line',
  'polyline',
  'polygon',
  'path',
  'text',
  'tspan',
  'title',
]
const SVG_ATTRIBUTES = [
  'viewBox',
  'xmlns',
  'role',
  'ariaLabel',
  'x',
  'y',
  'x1',
  'y1',
  'x2',
  'y2',
  'dx',
  'dy',
  'cx',
  'cy',
  'r',
  'rx',
  'ry',
  'd',
  'points',
  'transform',
  'fill',
  'fillOpacity',
  'stroke',
  'strokeWidth',
  'strokeOpacity',
  'strokeDasharray',
  'strokeLinecap',
  'strokeLinejoin',
  'opacity',
  'fontSize',
  'fontWeight',
  'fontFamily',
  'textAnchor',
  'dominantBaseline',
]
/** Tags removed with their content; other unknown tags are unwrapped and keep their text */
const DROPPED = [
  'script',
  'style',
  'iframe',
  'object',
  'embed',
  'form',
  'textarea',
  'select',
  'button',
]
const UNSUPPORTED = new Set(['img', 'picture', 'source', 'input'])

const schema: SanitizeSchema = {
  ...defaultSchema,
  tagNames: [
    ...(defaultSchema.tagNames ?? []).filter((tag) => !UNSUPPORTED.has(tag)),
    'u',
    'mark',
    ...SVG_TAGS,
  ],
  attributes: {
    ...defaultSchema.attributes,
    ...Object.fromEntries(SVG_TAGS.map((tag) => [tag, SVG_ATTRIBUTES])),
  },
  strip: DROPPED,
}

/** HTML tags kept inside paragraphs; links are kept as they are outside paragraphs */
const INLINE = new Set(['b', 'i', 'u', 's', 'mark', 'sub', 'sup', 'kbd', 'br', 'a'])
/**
 * Tags that make a line HTML when they start it; Markdown already reads all but svg as HTML blocks
 */
const BLOCK = new Set(['div', 'details', 'table', 'svg', 'section', 'dl', 'blockquote', 'pre'])

type Node = {
  type: string
  value?: string
  tagName?: string
  properties?: Record<string, unknown>
  children?: Node[]
}

/**
 * Name of `<tag ...>`, `</tag>` or `<tag/>` and whether
 * it closes; empty for comments and declarations
 */
function tagOf(html: string): { name: string; closing: boolean } {
  const match = /^<(\/?)([a-zA-Z][a-zA-Z0-9-]*)/.exec(html)
  return { name: match?.[2].toLowerCase() ?? '', closing: match?.[1] === '/' }
}

/**
 * Keep only allowed HTML tags in a paragraph: DROPPED tags go with their content, others unwrap.
 * Runs at the Markdown stage so block tags mid-line do not escape the paragraph.
 */
function keepInline(children: Node[]): Node[] {
  const kept: Node[] = []
  let dropping = ''
  for (const child of children) {
    const tag = child.type === 'html' ? tagOf(child.value ?? '') : null
    if (dropping) {
      if (tag?.closing && tag.name === dropping) dropping = ''
      continue
    }
    if (!tag) kept.push(child.children ? { ...child, children: keepInline(child.children) } : child)
    else if (INLINE.has(tag.name)) kept.push(child)
    else if (!tag.closing && DROPPED.includes(tag.name)) dropping = tag.name
  }
  return kept
}

const PHRASING = new Set(['paragraph', 'heading', 'tableCell'])

function tidyMarkdown(node: Node) {
  for (const child of node.children ?? []) {
    if (PHRASING.has(child.type)) {
      const first = child.children?.[0]
      const block =
        child.type === 'paragraph' &&
        first?.type === 'html' &&
        BLOCK.has(tagOf(first.value ?? '').name)
      if (!block) child.children = keepInline(child.children ?? [])
    } else tidyMarkdown(child)
  }
}

/** Open links in a new tab */
function openLinksInNewTab(node: Node) {
  if (node.type === 'element' && node.tagName === 'a')
    node.properties = { ...node.properties, target: '_blank', rel: 'noopener noreferrer' }
  node.children?.forEach(openLinksInNewTab)
}

export const REPORT_REMARK: NonNullable<Options['remarkPlugins']> = [() => tidyMarkdown]
export const REPORT_REHYPE: NonNullable<Options['rehypePlugins']> = [
  rehypeRaw,
  [rehypeSanitize, schema],
  () => openLinksInNewTab,
]
