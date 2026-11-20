import { useLocation } from 'react-router-dom'
import { Search, Settings2 } from 'lucide-react'
import { icons } from '../../config/icons'
import { Avatar } from '../ui/avatar'
import { Tooltip } from '../ui/tooltip'

export function Header({ onMenu }: { onMenu: () => void }) {
  const location = useLocation()
  const currentPage = location.pathname.split('/').at(-1)?.split('-').map((word) => word[0]?.toUpperCase() + word.slice(1)).join(' ') ?? 'Workspace'
  const Menu = icons.menu
  const Bell = icons.bell
  return <header className="glass-nav glass-nav-b sticky top-0 z-20 flex h-16 items-center justify-between border-ivory/[.10] bg-gradient-to-r from-forest-deep/95 via-forest-deep/90 to-forest-surface/85 px-5 shadow-[0_8px_24px_rgb(7_20_18_/_0.18)] sm:px-8 lg:px-10"><div className="flex items-center gap-4"><button aria-label="Open navigation" onClick={onMenu} className="grid size-9 place-items-center rounded-control text-ink/85 transition-colors duration-fast hover:bg-ivory/[0.07] hover:text-[#F0BFD0] hover:shadow-[0_0_12px_rgb(var(--ivory)_/_0.08)] lg:hidden"><Menu size={18} /></button><div><p className="font-mono text-[0.61rem] uppercase tracking-[0.16em] text-ink/80">Workspace / <span className="text-[#D65F91]">{currentPage}</span></p><p className="mt-0.5 text-sm font-semibold text-ink">{currentPage}</p></div></div><div className="flex items-center gap-1.5 sm:gap-3"><div className="hidden h-9 w-48 items-center gap-2 rounded-control border border-ivory/[.18] bg-surface/65 px-3 text-xs text-ink/80 shadow-[inset_0_1px_0_rgb(var(--ivory)_/_0.04),0_4px_12px_rgb(7_20_18_/_0.12)] transition-[border-color,background-color,box-shadow] duration-fast hover:border-ivory/25 hover:bg-surface/75 focus-within:border-[#D65F91]/50 focus-within:shadow-[0_0_0_2px_rgb(214_95_145_/_0.12)] md:flex"><Search size={14}/>Search workspace</div><Tooltip label="Settings"><button aria-label="Settings" className="grid size-9 place-items-center rounded-control text-ink/85 transition-colors duration-fast hover:bg-ivory/[0.07] hover:text-[#F0BFD0] hover:shadow-[0_0_12px_rgb(var(--ivory)_/_0.08)]"><Settings2 size={16} /></button></Tooltip><Tooltip label="Notifications"><button aria-label="Notifications" className="relative grid size-9 place-items-center rounded-control text-ink/85 transition-colors duration-fast hover:bg-ivory/[0.07] hover:text-[#F0BFD0] hover:shadow-[0_0_12px_rgb(var(--ivory)_/_0.08)]"><Bell size={17} /><span className="absolute right-2 top-2 size-1.5 rounded-full bg-lily"/></button></Tooltip><Avatar name="AS" /></div></header>
}
