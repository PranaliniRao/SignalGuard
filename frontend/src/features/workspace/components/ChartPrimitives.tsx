import { motion } from 'framer-motion'
import { cn } from '../../../utils/cn'

export function TrendChart({ values, className }: { values: number[]; className?: string }) {
  const max = Math.max(...values); const min = Math.min(...values); const points = values.map((v, i) => `${(i / (values.length - 1)) * 100},${92 - ((v - min) / (max - min || 1)) * 72}`).join(' ')
  return <svg viewBox="0 0 100 100" preserveAspectRatio="none" className={cn('h-44 w-full overflow-visible', className)} aria-label="Risk trend chart"><defs><linearGradient id="trend" x1="0" x2="0" y1="0" y2="1"><stop stopColor="#8b5cf6" stopOpacity=".35"/><stop offset="1" stopColor="#8b5cf6" stopOpacity="0"/></linearGradient></defs><path d={`M 0,100 L ${points} L 100,100 Z`} fill="url(#trend)"/><motion.polyline points={points} fill="none" stroke="#9d72ff" strokeWidth="1.5" vectorEffect="non-scaling-stroke" initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 1.1, ease: 'easeOut' }}/>{values.map((v, i) => <circle key={i} cx={(i / (values.length - 1)) * 100} cy={92 - ((v - min) / (max - min || 1)) * 72} r="1.35" fill="#d8c9ff" vectorEffect="non-scaling-stroke" />)}</svg>
}

export function BarChart({ values }: { values: number[] }) { return <div className="flex h-44 items-end gap-2 pt-5">{values.map((v, index) => <div key={index} className="flex h-full flex-1 items-end"><motion.div initial={{ height: 0 }} animate={{ height: `${v}%` }} transition={{ delay: index * .05, duration: .5 }} className="w-full rounded-t-md bg-gradient-to-t from-violet to-[#b18cff]" /></div>)}</div> }

export function Donut({ value, label }: { value: number; label: string }) { return <div className="grid size-36 shrink-0 place-items-center rounded-full" style={{ background: `conic-gradient(#8b5cf6 ${value * 3.6}deg, rgb(255 255 255 / .08) 0)` }}><div className="grid size-24 place-items-center rounded-full bg-surface text-center"><strong className="text-2xl">{value}%</strong><span className="text-[.6rem] text-muted">{label}</span></div></div> }

export function Heatmap() { return <div className="grid grid-cols-12 gap-1.5">{Array.from({ length: 60 }, (_, i) => <motion.span initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: i * .012 }} key={i} className="aspect-square rounded-sm" style={{ backgroundColor: `rgb(139 92 246 / ${.08 + ((i * 17) % 9) * .08})` }} />)}</div> }
