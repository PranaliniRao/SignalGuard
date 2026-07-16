import type { PropsWithChildren, ReactNode } from 'react'
export function Dialog({ title, children }: PropsWithChildren<{ title: ReactNode }>) { return <section role="dialog" aria-modal="true" aria-label={typeof title === 'string' ? title : undefined} className="w-full max-w-lg rounded-panel border border-subtle bg-elevated p-6 shadow-panel"><h2 className="text-lg font-semibold">{title}</h2><div className="mt-4">{children}</div></section> }

