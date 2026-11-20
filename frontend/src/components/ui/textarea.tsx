import { forwardRef, type TextareaHTMLAttributes } from 'react'
import { cn } from '../../utils/cn'
export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(({ className, ...props }, ref) => <textarea ref={ref} className={cn('min-h-28 w-full resize-y rounded-control border border-subtle bg-canvas/55 px-3.5 py-3 text-sm text-ink placeholder:text-faint transition-[border-color,box-shadow,background-color] duration-fast hover:border-ivory/25 focus:border-accent/60 focus:bg-canvas/80 focus:shadow-[0_0_0_3px_rgb(var(--accent)_/_0.18)]', className)} {...props} />)
Textarea.displayName = 'Textarea'
