import Markdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'

import { REPORT_REHYPE, REPORT_REMARK } from '@/components/reportHtml'

/**
 * One Markdown body, so the user guide and report Notes share the same prose styles.
 * Raw HTML is not rendered unless `html` is on, which keeps only allowed tags (`reportHtml`).
 */
export function MarkdownBody({
  children,
  components,
  html = false,
}: {
  children: string
  components?: Components
  html?: boolean
}) {
  return (
    <div className="prose prose-sm max-w-none dark:prose-invert prose-headings:text-[14px] prose-headings:font-semibold prose-pre:border prose-pre:bg-panel-3 prose-pre:text-foreground prose-th:text-[12px] prose-td:align-top [&_:not(pre)>code]:rounded [&_:not(pre)>code]:border [&_:not(pre)>code]:bg-panel-2 [&_:not(pre)>code]:px-1 [&_:not(pre)>code]:py-0.5 [&_:not(pre)>code]:font-normal [&_:not(pre)>code]:before:content-none [&_:not(pre)>code]:after:content-none">
      <Markdown
        remarkPlugins={html ? [remarkGfm, ...REPORT_REMARK] : [remarkGfm]}
        rehypePlugins={html ? REPORT_REHYPE : undefined}
        components={components}
      >
        {children}
      </Markdown>
    </div>
  )
}
