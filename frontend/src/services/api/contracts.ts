export type HealthResponse = { status: string; service: string }
export type AnalysisSuccess = { success: true; analysis: Record<string, unknown> }
export type AnalysisFailure = { success: false; error: string }
export type AnalysisResponse = AnalysisSuccess | AnalysisFailure

