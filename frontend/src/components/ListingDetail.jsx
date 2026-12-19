import { useEffect } from 'react'
import { useListingsStore } from '../store/useListingsStore'

const BAR_COLORS = {
  '🔥 Steal': '#16a34a',
  '✓ Buen precio': '#0891b2',
  '~ Precio justo': '#d97706',
  '✗ Caro': '#dc2626',
}

export default function ListingDetail() {
  const { selectedListing, setSelectedListing, enrichListing } = useListingsStore()

  useEffect(() => {
    const handleKey = (e) => {
      if (e.key === 'Escape') setSelectedListing(null)
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [])

  if (!selectedListing) return null

  const l = selectedListing
  const name = [l.brand, l.model].filter(Boolean).join(' ') || l.title
  const barColor = BAR_COLORS[l.deal_label] || '#6b7280'

  const prices = [
    { label: 'Precio pedido', value: l.price_clp, color: '#f59e0b', fmt: l.price_clp_fmt },
    { label: 'Ref. ajustada', value: l.adjusted_ref_price_clp, color: '#6366f1', fmt: l.adjusted_ref_price_fmt },
    { label: 'Ref. base', value: l.reference_price_clp, color: '#64748b', fmt: l.reference_price_fmt },
    { label: 'MercadoLibre', value: l.mlc_median_clp, color: '#10b981', fmt: l.mlc_median_fmt },
    { label: 'Reverb (USD→CLP)', value: l.reverb_median_usd ? l.reverb_median_usd * 950 : null, color: '#3b82f6', fmt: l.reverb_median_fmt },
  ].filter(p => p.value)

  const maxPrice = Math.max(...prices.map(p => p.value))

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      onClick={() => setSelectedListing(null)}
    >
      <div
        className="bg-gray-900 border border-gray-700 rounded-2xl max-w-2xl w-full max-h-[90vh] overflow-y-auto"
        onClick={e => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between p-6 pb-4 border-b border-gray-800">
          <div>
            <h2 className="text-xl font-bold text-white">{name}</h2>
            <div className="flex gap-2 mt-1">
              {l.year && <span className="text-sm text-gray-400">{l.year}</span>}
              {l.category && (
                <span className="text-xs px-2 py-0.5 rounded bg-gray-800 text-gray-400 capitalize">
                  {l.category}
                </span>
              )}
            </div>
          </div>
          <button
            onClick={() => setSelectedListing(null)}
            className="text-gray-500 hover:text-white text-xl ml-4 flex-shrink-0"
          >
            ✕
          </button>
        </div>

        <div className="p-6 space-y-5">
          {/* Image + score */}
          <div className="flex gap-5">
            {l.image_url && (
              <img
                src={l.image_url}
                alt={name}
                className="w-40 h-40 object-cover rounded-xl flex-shrink-0"
              />
            )}
            <div className="flex-1">
              <div className="text-3xl font-black text-white mb-1">
                {l.price_clp_fmt || `$${l.price_clp?.toLocaleString()}`}
              </div>
              {l.deal_label && (
                <div
                  className="inline-block text-sm font-bold px-3 py-1 rounded-lg mb-3"
                  style={{ backgroundColor: barColor + '22', color: barColor, border: `1px solid ${barColor}44` }}
                >
                  {l.deal_label}
                </div>
              )}
              {l.deal_score !== null && (
                <div className="flex items-center gap-3">
                  <span className="text-4xl font-black" style={{ color: barColor }}>{l.deal_score}</span>
                  <div className="flex-1 bg-gray-800 rounded-full h-2">
                    <div
                      className="h-2 rounded-full"
                      style={{ width: `${Math.max(0, Math.min(100, l.deal_score))}%`, backgroundColor: barColor }}
                    />
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Price breakdown chart */}
          {prices.length > 0 && (
            <div>
              <h3 className="text-sm font-semibold text-gray-400 uppercase tracking-wide mb-3">
                Comparación de precios
              </h3>
              <div className="space-y-2">
                {prices.map(p => (
                  <div key={p.label} className="flex items-center gap-3">
                    <span className="text-xs text-gray-400 w-36 flex-shrink-0">{p.label}</span>
                    <div className="flex-1 bg-gray-800 rounded-full h-4 overflow-hidden">
                      <div
                        className="h-full rounded-full flex items-center justify-end pr-2 text-xs font-bold text-white"
                        style={{
                          width: `${(p.value / maxPrice) * 100}%`,
                          backgroundColor: p.color,
                          minWidth: '60px',
                        }}
                      >
                        {p.fmt || `$${Math.round(p.value).toLocaleString()}`}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Flags */}
          {((l.green_flags?.length || 0) + (l.red_flags?.length || 0)) > 0 && (
            <div>
              <h3 className="text-sm font-semibold text-gray-400 uppercase tracking-wide mb-2">Flags</h3>
              <div className="flex flex-wrap gap-2">
                {(l.green_flags || []).map((f, i) => (
                  <span key={i} className="text-xs bg-green-950 text-green-400 border border-green-900 rounded-full px-2.5 py-1">
                    ✓ {f}
                  </span>
                ))}
                {(l.red_flags || []).map((f, i) => (
                  <span key={i} className="text-xs bg-red-950 text-red-400 border border-red-900 rounded-full px-2.5 py-1">
                    ✗ {f}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Narrative */}
          {l.deal_narrative && (
            <div>
              <h3 className="text-sm font-semibold text-gray-400 uppercase tracking-wide mb-2">Análisis IA</h3>
              <p className="text-sm text-gray-300 bg-gray-800 rounded-xl p-4 italic leading-relaxed">
                {l.deal_narrative}
              </p>
            </div>
          )}

          {/* Details */}
          <div className="grid grid-cols-2 gap-2 text-sm">
            {l.condition && (
              <div className="bg-gray-800 rounded-lg p-3">
                <div className="text-gray-500 text-xs">Condición</div>
                <div className="text-white capitalize">{l.condition} ({l.condition_score}/10)</div>
              </div>
            )}
            {l.location && (
              <div className="bg-gray-800 rounded-lg p-3">
                <div className="text-gray-500 text-xs">Ubicación</div>
                <div className="text-white">{l.location}</div>
              </div>
            )}
            {l.seller_name && (
              <div className="bg-gray-800 rounded-lg p-3">
                <div className="text-gray-500 text-xs">Vendedor</div>
                <div className="text-white">{l.seller_name}</div>
              </div>
            )}
          </div>

          {/* Actions */}
          <div className="flex gap-3 pt-2">
            <a
              href={l.listing_url}
              target="_blank"
              rel="noopener noreferrer"
              className="flex-1 text-center bg-blue-600 hover:bg-blue-500 text-white font-semibold py-2.5 rounded-lg transition-colors"
            >
              Ver en Facebook →
            </a>
            <button
              onClick={() => enrichListing(l.id)}
              className="px-4 py-2.5 bg-gray-800 hover:bg-gray-700 text-gray-300 rounded-lg transition-colors text-sm"
            >
              Re-analizar
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
