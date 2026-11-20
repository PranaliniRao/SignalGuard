import { forwardRef, type ButtonHTMLAttributes } from 'react'
import { cn } from '../../utils/cn'

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'ghost' | 'danger'; size?: 'sm' | 'md' | 'lg' }
// Primary = restrained water-lily pink with forest text (6:1 contrast). Everything else stays in the forest/ivory family.
const variants = {
  primary: 'bg-lily text-forest-deep shadow-[0_8px_22px_rgb(var(--forest-deep)_/_0.38)] hover:bg-lily-hover hover:shadow-[0_12px_30px_rgb(var(--forest-deep)_/_0.45)]',
  secondary: 'border border-subtle bg-forest-surface/55 text-ink hover:border-accent/45 hover:bg-forest-surface/80',
  ghost: 'text-muted hover:bg-ivory/[0.07] hover:text-ink',
  danger: 'bg-danger text-forest-deep hover:bg-danger/90',
}
const sizes = { sm: 'h-9 px-3.5 text-xs', md: 'h-10 px-4 text-sm', lg: 'h-12 px-5 text-sm' }
/** Button styling for elements that must be real links (`<a>` / `<Link>`), so navigation stays semantic. */
export const buttonClasses = ({ variant = 'primary', size = 'md', className }: { variant?: keyof typeof variants; size?: keyof typeof sizes; className?: string } = {}) => cn('button-ripple inline-flex items-center justify-center gap-2 rounded-control font-semibold transition-[background-color,border-color,box-shadow,color,transform] duration-base ease-soft hover:-translate-y-px active:translate-y-0 disabled:pointer-events-none disabled:opacity-50 motion-reduce:transform-none', variants[variant], sizes[size], className)
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(({ className, variant = 'primary', size = 'md', type = 'button', ...props }, ref) => <button ref={ref} type={type} className={buttonClasses({ variant, size, className })} {...props} />)
Button.displayName = 'Button'
