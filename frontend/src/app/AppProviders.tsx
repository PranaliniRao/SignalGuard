import type { PropsWithChildren } from 'react'
import { AnimationProvider } from '../providers/AnimationProvider'
import { ThemeProvider } from '../providers/ThemeProvider'

export function AppProviders({ children }: PropsWithChildren) {
  return <ThemeProvider><AnimationProvider>{children}</AnimationProvider></ThemeProvider>
}

