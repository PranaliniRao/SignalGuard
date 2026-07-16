import { createContext, useContext, useState } from 'react'
import type { PropsWithChildren } from 'react'
import type { AnalysisSuccess } from '../services/api/contracts'

type AnalysisContextValue = {
  /** The raw backend response for the most recently completed analysis. */
  currentAnalysis: AnalysisSuccess | null
  /** Replace the current analysis with a new one. */
  setCurrentAnalysis: (response: AnalysisSuccess) => void
  /** Clear the stored analysis (e.g. on reset). */
  clearAnalysis: () => void
}

const AnalysisContext = createContext<AnalysisContextValue | null>(null)

export function AnalysisProvider({ children }: PropsWithChildren) {
  const [currentAnalysis, setCurrentAnalysis] = useState<AnalysisSuccess | null>(null)
  const clearAnalysis = () => setCurrentAnalysis(null)
  return (
    <AnalysisContext.Provider value={{ currentAnalysis, setCurrentAnalysis, clearAnalysis }}>
      {children}
    </AnalysisContext.Provider>
  )
}

export function useAnalysis(): AnalysisContextValue {
  const ctx = useContext(AnalysisContext)
  if (!ctx) throw new Error('useAnalysis must be used inside <AnalysisProvider>')
  return ctx
}
