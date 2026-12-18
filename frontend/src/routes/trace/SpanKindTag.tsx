import { Tag } from '@/components/ui/tag'
import { kindColor } from '@/routes/trace/format'

export function SpanKindTag({ kind }: { kind: string }) {
  return <Tag color={kindColor(kind)}>{kind}</Tag>
}
