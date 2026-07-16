import { Bookmark, Copy, Download, Printer, Save, Share2 } from 'lucide-react'
import { Button } from '../../../components/ui'
import { WhyFlaggedCard } from './WhyFlaggedCard'
import type { LiveAnalysisResult } from '../data/normalizeAnalysisResult'

export function ReportActions({ result }: { result: LiveAnalysisResult }) {
  const actions = [
    [Download, 'Download PDF'], [Share2, 'Share'], [Copy, 'Copy summary'],
    [Save, 'Save report'], [Bookmark, 'Compare later'], [Printer, 'Print'],
  ]
  return (
    <div className="space-y-5">
      <WhyFlaggedCard result={result} />
      <div className="flex flex-wrap gap-2">
        {actions.map(([Icon, label]) => {
          const ActionIcon = Icon as typeof Download
          return <Button key={label as string} variant="secondary" size="sm"><ActionIcon size={14} />{label as string}</Button>
        })}
      </div>
    </div>
  )
}
