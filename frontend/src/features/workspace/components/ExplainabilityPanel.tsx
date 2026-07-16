import { createExplainabilityModel } from '../data/explainabilityModel'
import { ExplainabilityCenter } from './ExplainabilityCenter'

/** Reusable report slot. A future report can pass a normalized live analysis model here. */
export function ExplainabilityPanel() { return <ExplainabilityCenter model={createExplainabilityModel()} /> }
