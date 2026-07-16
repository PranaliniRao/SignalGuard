import { cn } from '../../utils/cn'
export function Avatar({ name = 'User', className }: { name?: string; className?: string }) { return <span aria-label={name} className={cn('grid size-8 place-items-center rounded-full border border-cyan/25 bg-cyan/10 text-[0.7rem] font-bold text-cyan', className)}>{name.slice(0, 2).toUpperCase()}</span> }

