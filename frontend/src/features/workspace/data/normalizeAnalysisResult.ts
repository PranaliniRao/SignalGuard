import type { AnalysisSuccess } from '../../../services/api/contracts'

type RecordValue = Record<string, unknown>
export type AgentVerdict = 'manipulation' | 'benign' | null
export type LiveAgentResult = { key: string; name: string; status: string; confidence: number | null; summary: string; reasoning: string; contribution: number | null; available: boolean; verdict: AgentVerdict }
export type IntegrityStatus = 'complete' | 'partial' | 'degraded' | 'inconclusive'
export type LiveIntegrity = { status: IntegrityStatus; warnings: string[]; requiresHumanReview: boolean; unavailableAgents: string[] }
export type LiveAnalysisResult = { classification: string; confidence: number | null; primaryEmotion: string; emotionConfidence: number | null; technique: string; influentialAgent: string; extractedText: string; roberta: { prediction: string; confidence: number | null }; vision?: { ocr: string; summary: string }; agents: LiveAgentResult[]; judge: { decision: string; confidence: number | null; reasoning: string; status?: string }; metaJudge: { decision: string; confidence: number | null; agreement: number | null; summary: string; status?: string; fallback?: string; agreementInsufficient: boolean }; integrity: LiveIntegrity }
const labels: Record<string, string> = { intent: 'Intent Agent', vulnerability: 'Vulnerability Agent', emotion_exploitation: 'Emotion Agent', strategy: 'Strategy Agent', bias: 'Bias Agent', context: 'Context Agent', relationship: 'Relationship Agent', motive: 'Motive Agent' }
const record = (value: unknown): RecordValue => value && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : {}
const text = (value: unknown, fallback = 'Not available'): string => typeof value === 'string' && value.trim() ? value : fallback
const confidence = (value: unknown): number | null => typeof value === 'number' && Number.isFinite(value) ? Math.round((value <= 1 ? value * 100 : value) * 10) / 10 : null

// Labels that are NOT manipulation findings. Only used for payloads from older backends that
// do not send an explicit `verdict`; current backends send it (single source of truth).
const NON_FINDINGS = new Set(['none', 'no_manipulation', 'non_manipulative', 'benign', 'neutral', 'unknown', 'error', 'unavailable', 'not_available', '', 'sarcasm', 'humour', 'humor', 'romantic_conversation', 'parent_child_conversation', 'support_message', 'genuine_concern', 'formal_/_standard_communication'])
const normalizeLabel = (label: string) => label.trim().toLowerCase().replace(/[\s-]+/g, '_')

function agentAvailable(agent: RecordValue): boolean {
  return agent.available !== false && agent.status !== 'error' && !('error' in agent) && normalizeLabel(text(agent.label, '')) !== 'error'
}

function agentVerdict(key: string, agent: RecordValue, available: boolean): AgentVerdict {
  if (!available) return null
  if (agent.verdict === 'manipulation' || agent.verdict === 'benign') return agent.verdict
  if ('verdict' in agent || key === 'relationship') return null
  return NON_FINDINGS.has(normalizeLabel(text(agent.label, ''))) ? 'benign' : 'manipulation'
}

function strings(value: unknown): string[] { return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [] }

// Mirrors the backend's integrity summary; only used when the payload has none (older results).
function deriveIntegrity(agents: LiveAgentResult[], judge: RecordValue, meta: RecordValue): LiveIntegrity {
  const unavailable = agents.filter(a => !a.available)
  const warnings: string[] = []
  if (unavailable.length) warnings.push(`${unavailable.length} of ${agents.length} specialist agents were unavailable (${unavailable.map(a => a.name).join(', ')}). Their analysis is not included in the findings.`)
  if (judge.status === 'error') warnings.push('The Judge could not complete its analysis.')
  const final = text(meta.final_decision, text(judge.decision, ''))
  const inconclusive = meta.status === 'error' || final === 'inconclusive'
  if (meta.status === 'degraded') warnings.push('The final decision is unverified: the Meta Judge was unavailable and a fallback was used.')
  else if (inconclusive) warnings.push('No reliable final decision could be made (inconclusive).')
  if (meta.agreement_insufficient === true) warnings.push('Too few valid agent verdicts to compute a reliable agreement score.')
  const status: IntegrityStatus = inconclusive ? 'inconclusive' : meta.status === 'degraded' ? 'degraded' : warnings.length ? 'partial' : 'complete'
  return { status, warnings, requiresHumanReview: meta.requires_human_review === true || status === 'inconclusive' || status === 'degraded' || meta.agreement_insufficient === true, unavailableAgents: unavailable.map(a => a.key) }
}

export function normalizeAnalysisResult(response: AnalysisSuccess): LiveAnalysisResult {
  const analysis = response.analysis as RecordValue
  const roberta = record(analysis.roberta_output)
  const emotion = record(analysis.emotion_output)
  const vision = record(analysis.vision_output)
  const facts = record(vision.visual_facts)
  const judge = record(analysis.judge)
  const meta = record(analysis.meta_judge)
  const agentsRecord = record(analysis.agents)
  const agents: LiveAgentResult[] = Object.entries(agentsRecord).map(([key, value]) => {
    const agent = record(value)
    const available = agentAvailable(agent)
    return { key, name: labels[key] ?? text(agent.agent_name, key), status: text(agent.label), confidence: confidence(agent.confidence), summary: available ? text(agent.summary, text(agent.label)) : 'Analysis unavailable', reasoning: text(agent.reasoning), contribution: confidence(agent.risk_contribution), available, verdict: agentVerdict(key, agent, available) }
  })
  // Highlights come only from valid agent outputs that assert a manipulation finding.
  const byContribution = (a: LiveAgentResult, b: LiveAgentResult) => (b.contribution ?? -1) - (a.contribution ?? -1)
  const topFinding = agents.filter(a => a.available && a.verdict === 'manipulation').sort(byContribution)[0]
  const influential = agents.filter(a => a.available).sort(byContribution)[0]
  const hasVision = Object.keys(vision).length > 0
  const rawIntegrity = record(analysis.integrity)
  const integrity: LiveIntegrity = Array.isArray(rawIntegrity.warnings)
    ? { status: (['complete', 'partial', 'degraded', 'inconclusive'].includes(text(rawIntegrity.status, '')) ? rawIntegrity.status : 'partial') as IntegrityStatus, warnings: strings(rawIntegrity.warnings), requiresHumanReview: rawIntegrity.requires_human_review === true, unavailableAgents: strings(rawIntegrity.unavailable_agents) }
    : deriveIntegrity(agents, judge, meta)
  return {
    classification: text(meta.final_decision, text(judge.decision, text(roberta.label))),
    confidence: confidence(meta.confidence) ?? confidence(judge.confidence) ?? confidence(roberta.confidence),
    primaryEmotion: text(emotion.primary_emotion), emotionConfidence: confidence(emotion.confidence),
    technique: topFinding?.status ?? 'Not available', influentialAgent: influential?.name ?? 'Not available',
    extractedText: text(analysis.text_analyzed),
    roberta: { prediction: text(roberta.label), confidence: confidence(roberta.confidence) },
    vision: hasVision ? { ocr: text(vision.ocr_text, typeof facts.ocr_text === 'string' ? text(facts.ocr_text, 'No text detected') : text(vision.extracted_text, text(analysis.text_analyzed))), summary: text(facts.scene_description, text(vision.description, 'Not available')) } : undefined,
    agents,
    judge: { decision: text(judge.decision), confidence: confidence(judge.confidence), reasoning: text(judge.reasoning), status: text(judge.status, 'ok') },
    metaJudge: { decision: text(meta.final_decision), confidence: confidence(meta.confidence), agreement: confidence(meta.agreement_score), summary: text(meta.final_summary, text(meta.reasoning)), status: text(meta.status, 'ok'), fallback: typeof meta.fallback === 'string' ? meta.fallback : undefined, agreementInsufficient: meta.agreement_insufficient === true },
    integrity,
  }
}
