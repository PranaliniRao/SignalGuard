import { ArrowRight, RotateCcw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button } from '../../../components/ui'
import { AnalysisInputWorkspace } from '../components/AnalysisInputWorkspace'
import { AnalysisLoadingExperience } from '../components/AnalysisLoadingExperience'
import { PageShell, Panel } from '../components/PageShell'
import { analysisStages } from '../data/analysisMockData'

export function NewAnalysisPage() { const [started, setStarted] = useState(false); const [stage, setStage] = useState(0); const navigate = useNavigate(); useEffect(() => { if (!started || stage >= analysisStages.length - 1) return; const timer = window.setTimeout(() => setStage(current => current + 1), 620); return () => window.clearTimeout(timer) }, [started, stage]); const reset = () => { setStarted(false); setStage(0) }; return <PageShell eyebrow="Analysis workspace" title={started ? 'Building your analysis report' : 'Start a new analysis'} description={started ? 'This premium progress experience is driven by local placeholder timing only.' : 'Provide text, an image, or a URL placeholder to begin a guided review.'}>{!started ? <AnalysisInputWorkspace onAnalyze={() => setStarted(true)}/> : <><AnalysisLoadingExperience activeStage={stage}/>{stage === analysisStages.length - 1 && <Panel className="mt-5 flex flex-col items-start justify-between gap-4 sm:flex-row sm:items-center"><div><p className="text-base font-semibold">Report ready</p><p className="mt-1 text-sm text-muted">Your mock report contains the complete Phase 3 experience.</p></div><div className="flex gap-2"><Button variant="secondary" onClick={reset}><RotateCcw size={15}/>Start over</Button><Button onClick={() => navigate('/app/reports/RP-4821')}>Open report <ArrowRight size={15}/></Button></div></Panel>}</>}</PageShell> }
