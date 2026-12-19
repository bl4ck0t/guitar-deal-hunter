import ArsenalWidget from './components/ArsenalWidget'
import DealHunterWidget from './components/DealHunterWidget'
import Radar from './components/Radar'
import { useState } from 'react'

export default function App() {
  const [tab, setTab] = useState('radar')
  return (
    <div className="min-h-screen text-white" style={{ background: '#10191b' }}>
      <header className="border-b border-gray-800 px-6 py-4">
        <div className="max-w-7xl mx-auto flex items-center gap-3">
          <span className="text-2xl" style={{ color: '#b9f6cd' }}>◎</span>
          <div>
            <div className="text-lg font-semibold text-white leading-tight">Deal Radar</div>
            <p className="text-xs text-gray-400">Compra con evidencia</p>
          </div>
          <nav className="ml-auto flex gap-4 text-xs"><button onClick={() => setTab('radar')} className={tab === 'radar' ? 'text-green-200' : 'text-gray-400'}>Radar</button><button onClick={() => setTab('legacy')} className={tab === 'legacy' ? 'text-green-200' : 'text-gray-400'}>Mi arsenal / análisis anterior</button></nav>
        </div>
      </header>

      {tab === 'radar' ? <main><Radar /></main> : <main className="max-w-7xl mx-auto px-4 py-6 grid grid-cols-1 lg:grid-cols-[360px_1fr] gap-6 items-start">
        <ArsenalWidget />
        <DealHunterWidget />
      </main>}
    </div>
  )
}
