import { useState } from 'react'
import { useListingsStore } from '../store/useListingsStore'

const STEPS = [
  '1/4 Abriendo browser...',
  '2/4 Scrapeando listings...',
  '3/4 Consultando Reverb y MercadoLibre...',
  '4/4 Analizando con IA...',
]

export default function SearchPanel() {
  const [term, setTerm] = useState('')
  const [scrollCount, setScrollCount] = useState(3)
  const { scrapeNew, isScraping, enrichmentProgress } = useListingsStore()

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (!term.trim() || isScraping) return
    try {
      await scrapeNew(term.trim(), scrollCount)
    } catch {
      alert('Error al scrapear. Revisa que el backend esté corriendo.')
    }
  }

  const stepIndex = STEPS.indexOf(enrichmentProgress)

  return (
    <div className="bg-gray-900 border border-gray-800 rounded-xl p-6 mb-6">
      <h1 className="text-2xl font-bold text-white mb-1">
        🎸 Guitar Deal Hunter
      </h1>
      <p className="text-gray-400 text-sm mb-5">
        Encuentra las mejores ofertas de guitarras en Facebook Marketplace Santiago
      </p>

      <form onSubmit={handleSubmit} className="flex gap-3 flex-wrap">
        <input
          type="text"
          value={term}
          onChange={e => setTerm(e.target.value)}
          placeholder="ej: Fender Stratocaster, Gibson Les Paul..."
          className="flex-1 min-w-[200px] bg-gray-800 border border-gray-700 rounded-lg px-4 py-2.5 text-white placeholder-gray-500 focus:outline-none focus:border-blue-500"
          disabled={isScraping}
        />
        <select
          value={scrollCount}
          onChange={e => setScrollCount(Number(e.target.value))}
          className="bg-gray-800 border border-gray-700 rounded-lg px-3 py-2.5 text-white focus:outline-none focus:border-blue-500"
          disabled={isScraping}
        >
          <option value={1}>1 scroll</option>
          <option value={3}>3 scrolls</option>
          <option value={5}>5 scrolls</option>
          <option value={10}>10 scrolls</option>
        </select>
        <button
          type="submit"
          disabled={isScraping || !term.trim()}
          className="bg-blue-600 hover:bg-blue-500 disabled:bg-gray-700 disabled:cursor-not-allowed text-white font-semibold px-6 py-2.5 rounded-lg transition-colors"
        >
          {isScraping ? 'Buscando...' : 'Buscar en Marketplace'}
        </button>
      </form>

      {isScraping && (
        <div className="mt-5">
          <div className="flex gap-2 mb-3">
            {STEPS.map((step, i) => (
              <div
                key={step}
                className={`flex-1 h-1.5 rounded-full transition-colors ${
                  i <= stepIndex ? 'bg-blue-500' : 'bg-gray-700'
                }`}
              />
            ))}
          </div>
          <p className="text-sm text-blue-400 animate-pulse">
            {enrichmentProgress || 'Iniciando...'}
          </p>
        </div>
      )}
    </div>
  )
}
