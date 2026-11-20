import { forwardRef, type InputHTMLAttributes } from 'react'
import { cn } from '../../utils/cn'
export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(({ className, ...props }, ref) => <input ref={ref} className={cn('h-11 w-full rounded-control border border-subtle bg-canvas/55 px-3.5 text-sm text-ink placeholder:text-faint shadow-[inset_0_1px_0_rgb(var(--ivory)_/_0.03)] transition-[border-color,box-shadow,background-color] duration-fast hover:border-ivory/25 focus:border-accent/60 focus:bg-canvas/80 focus:shadow-[0_0_0_3px_rgb(var(--accent)_/_0.18)]', className)} {...props} />)
Input.displayName = 'Input'
