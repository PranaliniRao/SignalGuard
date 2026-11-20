import { TriangleAlert } from 'lucide-react'
import type { LiveAnalysisResult } from '../data/normalizeAnalysisResult'

const headline: Record<string, string> = {
  partial: 'Analysis completed with warnings',
  degraded: 'Unverified result - human review required',
  inconclusive: 'Analysis inconclusive - human review required',
}

/**
 * Shared by the live results view and the full report: warns when one or more agents
 * or upstream services failed, or when the final decision is unverified / inconclusive.
 * Renders nothing for a complete, fully verified analysis.
 */
export function AnalysisWarnings({ result }: { result: LiveAnalysisResult }) {
  const { integrity } = result
  if (integrity.status === 'complete' && !integrity.warnings.length && !integrity.requiresHumanReview) return null
  const title = headline[integrity.status] ?? (integrity.requiresHumanReview ? 'Human review required' : 'Analysis completed with warnings')
  return (
    <div role="alert" data-testid="analysis-warnings" data-status={integrity.status} className="rounded-panel border border-warning/30 bg-warning/10 p-4 text-sm">
      <div className="flex items-start gap-3">
        <TriangleAlert size={18} className="mt-0.5 shrink-0 text-warning" />
        <div>
          <p className="font-semibold text-warning">{title}</p>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-xs leading-5 text-muted">
            {integrity.warnings.map(warning => <li key={warning}>{warning}</li>)}
          </ul>
          {integrity.requiresHumanReview && <p className="mt-2 text-xs font-medium text-ink">Do not treat this analysis as fully verified.</p>}
        </div>
      </div>
    </div>
  )
}
