import { useListingsStore } from '../store/useListingsStore'

const CATEGORIES = ['all', 'electric', 'acoustic', 'bass', 'amp', 'pedal', 'other']
const SORTS = [
  { value: 'score', label: 'Score' },
  { value: 'price_asc', label: 'Precio ↑' },
  { value: 'price_desc', label: 'Precio ↓' },
  { value: 'date', label: 'Fecha' },
]

export default function FilterBar() {
  const { filters, setFilter, listings } = useListingsStore()

  const brands = [...new Set(listings.map(l => l.brand).filter(Boolean))].sort()

  return (
    <div className="bg-gray-900 border border-gray-800 rounded-xl p-4 mb-4 flex flex-wrap gap-4 items-center">
      {/* Category tabs */}
      <div className="flex gap-1 flex-wrap">
        {CATEGORIES.map(cat => (
          <button
            key={cat}
            onClick={() => setFilter('category', cat)}
            className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-colors capitalize ${
              filters.category === cat
                ? 'bg-blue-600 text-white'
                : 'bg-gray-800 text-gray-400 hover:bg-gray-700'
            }`}
          >
            {cat === 'all' ? 'Todos' : cat}
          </button>
        ))}
      </div>

      {/* Score slider */}
      <div className="flex items-center gap-2">
        <span className="text-gray-400 text-sm whitespace-nowrap">Score mín:</span>
        <input
          type="range"
          min={0}
          max={100}
          step={5}
          value={filters.min_score}
          onChange={e => setFilter('min_score', Number(e.target.value))}
          className="w-28 accent-blue-500"
        />
        <span className="text-white text-sm w-6">{filters.min_score}</span>
      </div>

      {/* Sort */}
      <div className="flex items-center gap-2 ml-auto">
        <span className="text-gray-400 text-sm">Ordenar:</span>
        <select
          value={filters.sort}
          onChange={e => setFilter('sort', e.target.value)}
          className="bg-gray-800 border border-gray-700 rounded-lg px-3 py-1.5 text-sm text-white focus:outline-none"
        >
          {SORTS.map(s => (
            <option key={s.value} value={s.value}>{s.label}</option>
          ))}
        </select>
      </div>
    </div>
  )
}
