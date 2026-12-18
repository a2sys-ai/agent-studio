import * as React from 'react'
import { Toaster as Sonner, toast, type ToasterProps } from 'sonner'

// sonner runs unstyled and is redrawn with tokens, so the color mode need not be passed separately.
function Toaster({ toastOptions, ...props }: ToasterProps) {
  return (
    <Sonner
      position="bottom-right"
      duration={4000}
      theme="light"
      closeButton
      style={{ '--width': '320px' } as React.CSSProperties}
      toastOptions={{
        unstyled: true,
        closeButtonAriaLabel: 'Close',
        ...toastOptions,
        classNames: {
          toast:
            'flex w-full items-center gap-3 rounded-lg border bg-popover px-4 py-3 font-sans text-[13px] text-popover-foreground shadow-lg',
          content: 'min-w-0 flex-1',
          title: 'font-normal',
          description: 'mt-0.5 text-xs text-muted-foreground',
          icon: 'shrink-0 [&_svg]:size-4',
          actionButton:
            'shrink-0 rounded-sm text-[13px] font-medium text-primary underline-offset-4 outline-none hover:underline focus-visible:ring-3 focus-visible:ring-ring/50',
          cancelButton:
            'shrink-0 rounded-sm text-[13px] font-medium text-muted-foreground underline-offset-4 outline-none hover:underline focus-visible:ring-3 focus-visible:ring-ring/50',
          closeButton:
            "order-last inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-btn-line bg-card text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 [&_svg]:size-3.5",
          ...toastOptions?.classNames,
        },
      }}
      {...props}
    />
  )
}

export { Toaster, toast }
