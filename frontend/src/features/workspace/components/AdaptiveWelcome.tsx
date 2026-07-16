import { AnimatePresence } from 'framer-motion'
import { useState } from 'react'
import { AICommandCenter } from './AICommandCenter'
import { HeroBanner } from './HeroBanner'

const welcomePreference = 'signalguard-welcome-experienced'

export function AdaptiveWelcome() { const [firstVisit, setFirstVisit] = useState(() => window.localStorage.getItem(welcomePreference) !== 'true'); const enterCommandCenter = () => { window.localStorage.setItem(welcomePreference, 'true'); setFirstVisit(false) }; return <AnimatePresence mode="wait">{firstVisit ? <HeroBanner key="hero-banner" onContinue={enterCommandCenter}/> : <AICommandCenter key="ai-command-center"/>}</AnimatePresence> }
