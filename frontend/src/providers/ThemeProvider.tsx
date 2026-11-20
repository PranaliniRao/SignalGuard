import type { PropsWithChildren } from 'react'
import { PaintingBackdrop } from '../components/layout/PaintingBackdrop'

/** App-wide theme root: the fixed painting sits below (z-0), all content above (z-10). */
export function ThemeProvider({ children }: PropsWithChildren) {
  return <div data-theme="dark" className="relative min-h-screen"><PaintingBackdrop /><div className="relative z-10 min-h-screen">{children}</div></div>
}
