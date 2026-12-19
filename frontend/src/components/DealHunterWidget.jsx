import { useEffect, useState } from 'react'
import { useDealsStore } from '../store/useDealsStore'
import DealCard from './DealCard'

const SORTS = [
  { value: 'score', label: 'Deal Score' },
  { value: 'price_asc', label: 'Precio ↑' },
  { value: 'price_desc', label: 'Precio ↓' },
  { value: 'date', label: 'Recientes' },
]

const ROLES = [
  { value: 'all', label: 'Todos' },
  { value: 'lead', label: '⚡ Lead' },
  { value: 'rhythm', label: '🎵 Rhythm' },
  { value: 'metal', label: '🤘 Metal' },
  { value: 'blues-jazz', label: '🎷 Blues/Jazz' },
  { value: 'all-rounder', label: '🌟 All-rounder' },
  { value: 'studio', label: '🎙️ Studio' },
  { value: 'bass', label: '🔊 Bass' },
  { value: 'acoustic', label: '🌿 Acoustic' },
]

function Spinner() {
  return (
    <svg className="animate-spin h-4 w-4" viewBox="0 0 24 24" fill="none">
      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
    </svg>
  )
}

export default function DealHunterWidget() {
  const { deals, filters, isAnalyzing, isLoading, fetchDeals, submitDeal, deleteDeal, setFilter } = useDealsStore()
  const [rawText, setRawText] = useState('')
  const [error, setError] = useState(null)
  const [successId, setSuccessId] = useState(null)

  useEffect(() => { fetchDeals() }, [])

  const handleAnalyze = async () => {
    if (!rawText.trim() || isAnalyzing) return
    setError(null)
    setSuccessId(null)
    try {
      const deal = await submitDeal(rawText.trim())
      setRawText('')
      setSuccessId(deal.id)
      setTimeout(() => setSuccessId(null), 3000)
    } catch {
      setError('Error al analizar. Verifica que Ollama esté corriendo (ollama serve).')
    }
  }

  const handleKeyDown = (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') handleAnalyze()
  }

  return (
    <div className="flex flex-col gap-5">
      {/* Paste panel */}
      <div className="bg-gray-900 border border-gray-800 rounded-2xl p-5">
        <div className="flex items-start justify-between mb-1">
          <h2 className="text-lg font-bold text-white">Deal Hunter</h2>
          {isAnalyzing && (
            <div className="flex items-center gap-2 text-xs text-amber-400">
              <Spinner /> Analizando con IA...
            </div>
          )}
        </div>
        <p className="text-xs text-gray-500 mb-4">
          Pega el texto de una publicación de Facebook Marketplace y la IA la analiza
        </p>

        <textarea
          value={rawText}
          onChange={e => setRawText(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={isAnalyzing}
          placeholder={"Guitarra Dean Modifier ML\n$1.200.000\nPublicado hace 11 horas en Santiago, RM\nDetalles\nEstado\nUsado - Aceptable\n...\n\nPega aquí el texto completo · Ctrl+Enter para analizar"}
          rows={8}
          className="w-full bg-gray-800 text-white text-sm rounded-xl px-4 py-3 border border-gray-700 focus:border-gray-500 outline-none resize-none font-mono disabled:opacity-50"
        />

        {error && (
          <p className="text-red-400 text-xs mt-2 bg-red-950 rounded-lg px-3 py-2">{error}</p>
        )}
        {successId && (
          <p className="text-green-400 text-xs mt-2 bg-green-950 rounded-lg px-3 py-2">
            Deal agregado y analizado correctamente.
          </p>
        )}

        <button
          onClick={handleAnalyze}
          disabled={isAnalyzing || !rawText.trim()}
          className="mt-3 w-full bg-white text-black font-bold text-sm py-2.5 rounded-xl hover:bg-gray-100 transition-colors disabled:opacity-40 disabled:cursor-not-allowed flex items-center justify-center gap-2"
        >
          {isAnalyzing ? <><Spinner /> Analizando...</> : 'Analizar publicación'}
        </button>
      </div>

      {/* Rankings panel */}
      <div className="bg-gray-900 border border-gray-800 rounded-2xl p-5">
        <div className="flex items-center justify-between mb-4">
          <h3 className="font-semibold text-white">Rankings</h3>
          <span className="text-xs text-gray-500">{deals.length} deals</span>
        </div>

        {/* Filters */}
        <div className="flex flex-col gap-2 mb-5">
          <div className="flex gap-1.5 flex-wrap">
            {SORTS.map(s => (
              <button
                key={s.value}
                onClick={() => setFilter('sort', s.value)}
                className={`text-xs px-3 py-1.5 rounded-lg border transition-colors ${
                  filters.sort === s.value
                    ? 'bg-white text-black border-white'
                    : 'bg-gray-800 text-gray-400 border-gray-700 hover:border-gray-500'
                }`}
              >
                {s.label}
              </button>
            ))}
          </div>
          <div className="flex gap-1.5 flex-wrap">
            {ROLES.map(r => (
              <button
                key={r.value}
                onClick={() => setFilter('role', r.value)}
                className={`text-xs px-2.5 py-1 rounded-lg border transition-colors ${
                  filters.role === r.value
                    ? 'bg-gray-600 text-white border-gray-400'
                    : 'bg-gray-800 text-gray-500 border-gray-700 hover:border-gray-500'
                }`}
              >
                {r.label}
              </button>
            ))}
          </div>
        </div>

        {/* Deal list */}
        {isLoading ? (
          <div className="flex items-center justify-center gap-2 py-12 text-gray-600 text-sm">
            <Spinner /> Cargando...
          </div>
        ) : deals.length === 0 ? (
          <div className="text-center py-16">
            <div className="text-5xl mb-3">🎸</div>
            <p className="text-sm text-gray-500">No hay deals todavía.</p>
            <p className="text-xs text-gray-600 mt-1">Pega una publicación de Facebook arriba para empezar.</p>
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {deals.map((deal, idx) => (
              <DealCard
                key={deal.id}
                deal={deal}
                rank={idx + 1}
                onDelete={() => deleteDeal(deal.id)}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
