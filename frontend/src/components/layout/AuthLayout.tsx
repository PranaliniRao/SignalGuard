import { Outlet } from 'react-router-dom'
import { BrandMark } from '../brand/BrandMark'

export function AuthLayout() {
  return <div className="grid min-h-screen lg:grid-cols-[1.05fr_0.95fr]"><section className="glass-nav glass-nav-r relative hidden overflow-hidden p-12 lg:flex lg:flex-col"><div className="absolute inset-0 grid-line opacity-40" /><div className="relative"><BrandMark /></div><div className="relative my-auto max-w-lg"><p className="eyebrow">Manipulation intelligence</p><h1 className="mt-6 font-display text-5xl font-medium leading-[1.04] tracking-editorial">Evidence-led clarity for the signals that matter.</h1><p className="mt-6 max-w-md text-base leading-7 text-muted">A calm, auditable space for understanding the language and imagery that shapes decisions.</p></div><p className="relative font-mono text-[0.65rem] uppercase tracking-[0.16em] text-muted">SignalGuard / Secure workspace</p></section><main className="grid place-items-center px-5 py-14 sm:p-10"><div className="glass-feature w-full max-w-md p-7 sm:p-9"><div className="mb-10 lg:hidden"><BrandMark /></div><Outlet /></div></main></div>
}

