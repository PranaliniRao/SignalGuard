import { forwardRef, type InputHTMLAttributes } from 'react'
import { cn } from '../../utils/cn'
export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(({ className, ...props }, ref) => <input ref={ref} className={cn('h-11 w-full rounded-control border border-subtle bg-canvas/60 px-3.5 text-sm text-ink placeholder:text-muted/65 transition-colors hover:border-white/10 focus:border-violet/60', className)} {...props} />)
Input.displayName = 'Input'
