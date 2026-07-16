import type { PropsWithChildren } from 'react'
import { Dialog } from './dialog'
export function Modal({ open, title, children }: PropsWithChildren<{ open: boolean; title: string }>) { return open ? <div className="fixed inset-0 z-50 grid place-items-center bg-canvas/80 p-4 backdrop-blur-sm"><Dialog title={title}>{children}</Dialog></div> : null }

