import type { PropsWithChildren } from 'react'
import { AnimationProvider } from '../providers/AnimationProvider'
import { ThemeProvider } from '../providers/ThemeProvider'
import { ToastProvider } from '../components/ui'

export function AppProviders({ children }: PropsWithChildren) {
  return <ThemeProvider><AnimationProvider><ToastProvider>{children}</ToastProvider></AnimationProvider></ThemeProvider>
}
