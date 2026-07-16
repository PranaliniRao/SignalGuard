import { useState } from 'react'
import { Outlet } from 'react-router-dom'
import { Header } from './Header'
import { Sidebar } from './Sidebar'

export function ApplicationLayout() {
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [collapsed, setCollapsed] = useState(false)
  return <div className="min-h-screen bg-canvas"><Sidebar open={sidebarOpen} collapsed={collapsed} onClose={() => setSidebarOpen(false)} onToggle={() => setCollapsed(!collapsed)} /><div className={`min-h-screen transition-[padding] duration-300 ${collapsed ? 'lg:pl-[5.5rem]' : 'lg:pl-[17.25rem]'}`}><Header onMenu={() => setSidebarOpen(true)} /><main className="mx-auto max-w-[110rem] px-5 py-9 sm:px-8 lg:px-10 lg:py-11"><Outlet /></main></div></div>
}
