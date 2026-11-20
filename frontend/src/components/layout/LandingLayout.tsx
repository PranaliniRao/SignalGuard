import { Outlet } from 'react-router-dom'
import { BrandMark } from '../brand/BrandMark'
import { buttonClasses } from '../ui/button'
import { Footer } from './Footer'

export function LandingLayout() {
  return <div className="landing-type min-h-screen overflow-hidden"><header className="glass-nav glass-nav-b border-ivory/[.10] bg-gradient-to-r from-forest-deep/95 via-forest-deep/90 to-forest-surface/85 shadow-[0_8px_24px_rgb(7_20_18_/_0.18)]"><div className="mx-auto flex h-20 max-w-7xl items-center justify-between gap-2 px-5 sm:px-8 lg:px-10"><BrandMark /><nav className="hidden items-center gap-7 text-sm font-medium text-ink/85 md:flex" aria-label="Landing navigation"><a href="#technology" className="transition-colors duration-fast hover:text-[#F0BFD0] hover:drop-shadow-[0_0_8px_rgb(240_191_208_/_0.14)]">Technology</a><a href="#research" className="transition-colors duration-fast hover:text-[#F0BFD0] hover:drop-shadow-[0_0_8px_rgb(240_191_208_/_0.14)]">Research</a></nav><div className="flex items-center gap-2 sm:gap-3"><a href="/login" className={buttonClasses({ variant: 'ghost', size: 'sm', className: 'max-sm:px-2.5 text-ink/85' })}>Sign in</a><a href="/app" className={buttonClasses({ size: 'sm', className: 'bg-[#D65F91] shadow-[0_6px_18px_rgb(214_95_145_/_0.22)] hover:bg-[#C64F80] hover:shadow-[0_10px_24px_rgb(214_95_145_/_0.28)]' })}>Open workspace</a></div></div></header><main><Outlet /></main><Footer /></div>
}

