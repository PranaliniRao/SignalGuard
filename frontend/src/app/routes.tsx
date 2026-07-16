import { Navigate, createBrowserRouter } from 'react-router-dom'
import { ApplicationLayout } from '../components/layout/ApplicationLayout'
import { AuthLayout } from '../components/layout/AuthLayout'
import { LandingLayout } from '../components/layout/LandingLayout'
import { ForgotPasswordPage } from '../features/auth/pages/ForgotPasswordPage'
import { LoginPage } from '../features/auth/pages/LoginPage'
import { SignUpPage } from '../features/auth/pages/SignUpPage'
import { LandingPage } from '../features/landing/pages/LandingPage'
import { AboutPage } from '../features/workspace/pages/AboutPage'
import { AnalyticsPage } from '../features/workspace/pages/AnalyticsPage'
import { AnalysisReportPage } from '../features/workspace/pages/AnalysisReportPage'
import { CommunityIntelligencePage } from '../features/workspace/pages/CommunityIntelligencePage'
import { CompareReportsPage } from '../features/workspace/pages/CompareReportsPage'
import { DashboardPage } from '../features/workspace/pages/DashboardPage'
import { HelpPage } from '../features/workspace/pages/HelpPage'
import { HistoryPage } from '../features/workspace/pages/HistoryPage'
import { ImageAnalysisPage } from '../features/workspace/pages/ImageAnalysisPage'
import { IntelligenceCenterPage } from '../features/workspace/pages/IntelligenceCenterPage'
import { NewAnalysisPage } from '../features/workspace/pages/NewAnalysisPage'
import { ProfilePage } from '../features/workspace/pages/ProfilePage'
import { SavedReportsPage } from '../features/workspace/pages/SavedReportsPage'
import { SettingsPage } from '../features/workspace/pages/SettingsPage'
import { TextAnalysisPage } from '../features/workspace/pages/TextAnalysisPage'

export const router = createBrowserRouter([
  { element: <LandingLayout />, children: [{ path: '/', element: <LandingPage /> }] },
  { element: <AuthLayout />, children: [
    { path: '/login', element: <LoginPage /> },
    { path: '/sign-up', element: <SignUpPage /> },
    { path: '/forgot-password', element: <ForgotPasswordPage /> },
  ] },
  { path: '/app', element: <ApplicationLayout />, children: [
    { index: true, element: <Navigate to="dashboard" replace /> },
    { path: 'dashboard', element: <DashboardPage /> },
    { path: 'new-analysis', element: <NewAnalysisPage /> },
    { path: 'reports/:reportId', element: <AnalysisReportPage /> },
    { path: 'text-analysis', element: <TextAnalysisPage /> },
    { path: 'image-analysis', element: <ImageAnalysisPage /> },
    { path: 'history', element: <HistoryPage /> },
    { path: 'saved-reports', element: <SavedReportsPage /> },
    { path: 'analytics', element: <AnalyticsPage /> },
    { path: 'intelligence', element: <IntelligenceCenterPage /> },
    { path: 'compare-reports', element: <CompareReportsPage /> },
    { path: 'community-intelligence', element: <CommunityIntelligencePage /> },
    { path: 'settings', element: <SettingsPage /> },
    { path: 'profile', element: <ProfilePage /> },
    { path: 'help', element: <HelpPage /> },
    { path: 'about', element: <AboutPage /> },
    { path: '*', element: <Navigate to="dashboard" replace /> },
  ] },
])
