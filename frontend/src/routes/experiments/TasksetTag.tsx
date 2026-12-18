import { Tag } from '@/components/ui/tag'
import { cn } from '@/lib/utils'

/**
 * Manual taskset labels include a digest, so truncate and keep the full label in title.
 * max-w-full only widens table cells without a set width, so use the Taskset select's cap.
 */
export function TasksetTag({ label, className }: { label: string; className?: string }) {
  return (
    <Tag className={cn('max-w-[300px]', className)} title={label}>
      <span className="min-w-0 truncate">{label}</span>
    </Tag>
  )
}
