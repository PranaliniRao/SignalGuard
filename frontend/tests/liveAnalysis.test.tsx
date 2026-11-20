import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { AnalysisWarnings } from '../src/features/workspace/components/AnalysisWarnings'
import { ExecutiveSummary } from '../src/features/workspace/components/ExecutiveSummary'
import { JudgeDecisionPanel } from '../src/features/workspace/components/JudgeDecisionPanel'
import { LiveAnalysisResults } from '../src/features/workspace/components/LiveAnalysisResults'
import { normalizeAnalysisResult } from '../src/features/workspace/data/normalizeAnalysisResult'
import type { AnalysisSuccess } from '../src/services/api/contracts'

// ---- payload factories: shaped exactly like the backend's /analyze response -------------
const agent = (label: string, extra: Record<string, unknown> = {}) => ({ agent_name: label, label, confidence: 0.7, reasoning: `${label} reasoning`, evidence: [], risk_contribution: 0.5, available: true, verdict: 'manipulation', ...extra })
const benign = (label = 'none') => agent(label, { verdict: 'benign', risk_contribution: 0.1 })
const failed = (name: string) => ({ agent_name: name, available: false, status: 'error', error: 'The AI analysis service is temporarily unavailable. Please try again later.', label: 'error', verdict: null, confidence: 0, reasoning: 'Analysis unavailable: The AI analysis service is temporarily unavailable. Please try again later.', evidence: [], risk_contribution: 0 })
const integrity = (status: string, warnings: string[] = [], review = false, unavailable: string[] = []) => ({ status, warnings, requires_human_review: review, unavailable_agents: unavailable, valid_agent_verdicts: 7 })

function payload(over: Record<string, unknown> = {}): AnalysisSuccess {
  return {
    success: true,
    analysis: {
      input_type: 'text', text_analyzed: 'Act now or lose everything.',
      roberta_output: { label: 'manipulative', confidence: 0.93 },
      emotion_output: { primary_emotion: 'fear', confidence: 0.9, all_emotions: { fear: 0.9 } },
      agents: { intent: agent('fear induction'), vulnerability: agent('fear'), strategy: agent('urgency tactics', { risk_contribution: 0.9 }), bias: benign('none'), context: benign('formal / standard communication'), relationship: { ...agent('stranger'), verdict: null } },
      judge: { decision: 'manipulation', confidence: 0.8, reasoning: 'judge reasoning' },
      meta_judge: { final_decision: 'manipulation', confidence: 0.9, agreement_score: 0.88, final_summary: 'Meta Judge final decision: manipulation', reasoning: 'meta reasoning' },
      integrity: integrity('complete'),
      ...over,
    },
  } as AnalysisSuccess
}

const render = (node: React.ReactElement) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>)
const live = (response: AnalysisSuccess) => render(<LiveAnalysisResults result={normalizeAnalysisResult(response)} onReset={() => {}} />)

const degradedMeta = { final_decision: 'manipulation', confidence: 0, agreement_score: 0.8, status: 'degraded', fallback: 'judge', requires_human_review: true, final_summary: 'Meta Judge unavailable - fell back to judge: manipulation (unverified, confidence not available). Human review required.' }
const tieMeta = { final_decision: 'inconclusive', confidence: 0, agreement_score: 0.5, status: 'error', fallback: 'tie', requires_human_review: true, final_summary: 'Meta Judge analysis inconclusive - no final decision could be made. This is NOT a clean result. Human review required.' }

describe('LiveAnalysisResults warnings', () => {
  it('shows no warning banner for a complete, verified analysis', () => {
    const html = live(payload())
    assert.ok(!html.includes('data-testid="analysis-warnings"'))
    assert.ok(html.includes('Analysis complete'))
    assert.ok(!html.includes('Analysis unverified'))
  })

  it('shows the degraded / unverified warning (same component as the report page)', () => {
    const response = payload({ meta_judge: degradedMeta, integrity: integrity('degraded', ['The final decision is unverified: the Meta Judge was unavailable and a fallback was used.'], true) })
    const html = live(response)
    assert.ok(html.includes('data-testid="analysis-warnings"') && html.includes('data-status="degraded"'))
    assert.ok(html.includes('Unverified result - human review required'))
    assert.ok(html.includes('the Meta Judge was unavailable'))
    assert.ok(html.includes('Do not treat this analysis as fully verified.'))
    assert.ok(html.includes('Analysis unverified'), 'must not say a plain "Analysis complete"')
    assert.ok(!html.includes('Analysis complete'))
    // confidence 0 is "not available", never a fake "0%" final confidence
    assert.ok(html.includes('Not available') && html.includes('Unverified'))
    // the report page renders the very same component -> identical warning
    const result = normalizeAnalysisResult(response)
    assert.equal(render(<AnalysisWarnings result={result} />).includes('Unverified result - human review required'), true)
  })

  it('shows failed agents as unavailable and warns about them', () => {
    const response = payload({
      agents: { intent: failed('Intent Agent'), strategy: failed('Strategy Agent'), vulnerability: agent('fear'), bias: benign() },
      integrity: integrity('partial', ['2 of 4 specialist agents were unavailable (intent, strategy). Their analysis is not included in the findings.'], false, ['intent', 'strategy']),
    })
    const html = live(response)
    assert.ok(html.includes('data-status="partial"') && html.includes('Analysis completed with warnings'))
    assert.ok(html.includes('2 of 4 specialist agents were unavailable'))
    assert.ok(html.includes('aria-label="Analysis unavailable"'), 'failed agents get the warning icon')
    assert.equal((html.match(/aria-label="Analysis unavailable"/g) ?? []).length, 2)
    assert.ok(html.includes('Analysis complete with warnings'))
    // a failed agent is never presented as a finding
    const result = normalizeAnalysisResult(response)
    assert.equal(result.technique, 'fear')
    assert.deepEqual(result.agents.filter(a => !a.available).map(a => a.key), ['intent', 'strategy'])
    assert.ok(result.agents.every(a => !(a.verdict === 'manipulation' && !a.available)))
  })

  it('shows an exact-tie fallback as inconclusive and requiring human review', () => {
    const response = payload({ meta_judge: tieMeta, judge: { decision: 'inconclusive', status: 'error', confidence: 0, reasoning: 'Judge could not produce a decision: The AI analysis service is busy. Please try again in a moment.' }, integrity: integrity('inconclusive', ['No reliable final decision could be made (inconclusive).', 'The fallback vote was an exact tie between manipulation and benign signals.'], true) })
    const html = live(response)
    assert.ok(html.includes('data-status="inconclusive"') && html.includes('Analysis inconclusive - human review required'))
    assert.ok(html.includes('exact tie'))
    assert.ok(html.includes('inconclusive'))
    assert.ok(!html.includes('No manipulation detected') && !html.includes('Non-Manipulative'))
    const result = normalizeAnalysisResult(response)
    assert.equal(result.classification, 'inconclusive')
    assert.equal(result.integrity.requiresHumanReview, true)
    const summary = render(<ExecutiveSummary result={result} />)
    assert.ok(summary.includes('Inconclusive - not a clean result') && summary.includes('Unverified - human review required'))
    const panel = render(<JudgeDecisionPanel result={result} />)
    assert.ok(panel.includes('Inconclusive') && panel.includes('bg-warning/10') && !panel.includes('bg-success/10'))
  })

  it('does not present an unreliable agreement score as a real percentage', () => {
    const response = payload({ meta_judge: { final_decision: 'manipulation', confidence: 0.9, agreement_score: 0, agreement_insufficient: true, requires_human_review: true, final_summary: 'Meta Judge final decision: manipulation (agreement score unavailable: too few valid agent verdicts).' }, integrity: integrity('partial', ['Too few valid agent verdicts to compute a reliable agreement score.'], true) })
    const html = live(response)
    assert.ok(html.includes('Insufficient valid agent verdicts'))
    assert.ok(html.includes('Too few valid agent verdicts'))
  })

  it('derives warnings for older payloads that carry no integrity block', () => {
    const response = payload({ integrity: undefined, meta_judge: degradedMeta, agents: { intent: failed('Intent Agent'), bias: benign() } })
    const result = normalizeAnalysisResult(response)
    assert.equal(result.integrity.status, 'degraded')
    assert.equal(result.integrity.requiresHumanReview, true)
    assert.ok(result.integrity.warnings.some(w => w.includes('unavailable')))
    assert.ok(live(response).includes('data-testid="analysis-warnings"'))
  })
})

describe('highlights and techniques', () => {
  it('benign / failed / descriptive agents never become the highlighted technique', () => {
    const response = payload({ agents: { intent: benign('none'), strategy: failed('Strategy Agent'), context: benign('sarcasm'), relationship: { ...agent('authority figure'), verdict: null }, bias: benign('no_manipulation') } })
    const result = normalizeAnalysisResult(response)
    assert.equal(result.technique, 'Not available')
    assert.ok(!['none', 'error', 'sarcasm', 'authority figure', 'no_manipulation'].includes(result.technique))
  })

  it('falls back to label rules for legacy payloads without verdicts', () => {
    const legacy = { intent: { label: 'fear induction', confidence: 0.8, risk_contribution: 0.8 }, bias: { label: 'none', confidence: 0.8, risk_contribution: 0.1 }, strategy: { label: 'error', error: 'x', confidence: 0, risk_contribution: 0 }, relationship: { label: 'stranger', confidence: 0.5, risk_contribution: 0.2 } }
    const result = normalizeAnalysisResult(payload({ agents: legacy, integrity: undefined }))
    assert.equal(result.technique, 'fear induction')
    const byKey = Object.fromEntries(result.agents.map(a => [a.key, a]))
    assert.equal(byKey.strategy?.available, false)
    assert.equal(byKey.bias?.verdict, 'benign')
    assert.equal(byKey.relationship?.verdict, null)
  })
})
