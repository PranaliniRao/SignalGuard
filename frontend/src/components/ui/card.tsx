import type { HTMLAttributes } from 'react'
import { cn } from '../../utils/cn'
/** Standard card = the shared glass surface (see `.glass-card` in globals.css). */
export function Card({ className, ...props }: HTMLAttributes<HTMLDivElement>) { return <div className={cn('glass-card transition-[transform,border-color,box-shadow] duration-base ease-soft motion-reduce:transition-none', className)} {...props} /> }
