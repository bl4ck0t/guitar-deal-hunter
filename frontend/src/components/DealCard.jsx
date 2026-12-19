import { useState } from 'react'

const SCORE_COLORS = {
  '🔥 Steal': 'text-green-400 bg-green-950 border-green-800',
  '✓ Buen precio': 'text-cyan-400 bg-cyan-950 border-cyan-800',
  '~ Precio justo': 'text-amber-400 bg-amber-950 border-amber-800',
  '✗ Caro': 'text-red-400 bg-red-950 border-red-800',
}

const SCORE_BAR = {
  '🔥 Steal': 'bg-green-500',
  '✓ Buen precio': 'bg-cyan-500',
  '~ Precio justo': 'bg-amber-500',
  '✗ Caro': 'bg-red-500',
}

const CONDITION_COLORS = {
  excellent: 'bg-green-800 text-green-200',
  good: 'bg-blue-800 text-blue-200',
  fair: 'bg-yellow-800 text-yellow-200',
  poor: 'bg-red-900 text-red-200',
}

const ROLE_COLORS = {
  lead: 'bg-yellow-900 text-yellow-300',
  rhythm: 'bg-blue-900 text-blue-300',
  metal: 'bg-red-900 text-red-300',
  'blues-jazz': 'bg-purple-900 text-purple-300',
  'all-rounder': 'bg-green-900 text-green-300',
  studio: 'bg-cyan-900 text-cyan-300',
  bass: 'bg-orange-900 text-orange-300',
  acoustic: 'bg-emerald-900 text-emerald-300',
}

const ROLE_ICONS = {
  lead: '⚡', rhythm: '🎵', metal: '🤘', 'blues-jazz': '🎷',
  'all-rounder': '🌟', studio: '🎙️', bass: '🔊', acoustic: '🌿',
}

export default function DealCard({ deal, rank, onDelete }) {
  const [showNarrative, setShowNarrative] = useState(false)
  const [imgError, setImgError] = useState(false)

  const labelColor = SCORE_COLORS[deal.deal_label] || 'text-gray-400 bg-gray-800 border-gray-700'
  const barColor = SCORE_BAR[deal.deal_label] || 'bg-gray-600'
  const condColor = CONDITION_COLORS[deal.condition] || 'bg-gray-700 text-gray-300'
  const roleColor = ROLE_COLORS[deal.role] || 'bg-gray-700 text-gray-400'

  const name = [deal.brand, deal.model].filter(Boolean).join(' ') || deal.title
  const redFlags = deal.red_flags || []
  const greenFlags = deal.green_flags || []

  const pctDiscount = deal.adjusted_ref_price_clp && deal.price_clp
    ? Math.round(((deal.adjusted_ref_price_clp - deal.price_clp) / deal.adjusted_ref_price_clp) * 100)
    : null

  const priceStr = deal.price_clp_fmt || (deal.price_clp ? `$${deal.price_clp.toLocaleString('es-CL')}` : '—')

  return (
    <div className="bg-gray-900 border border-gray-800 rounded-xl overflow-hidden hover:border-gray-700 transition-colors">
      <div className="flex gap-4 p-4">
        {/* Rank + image */}
        <div className="flex flex-col items-center gap-2 flex-shrink-0">
          <span className="text-xs font-bold text-gray-600 bg-gray-800 rounded-md px-2 py-0.5">
            #{rank}
          </span>
          <div className="w-20 h-20 rounded-lg overflow-hidden bg-gray-800 flex items-center justify-center flex-shrink-0">
            {deal.photo_url && !imgError ? (
              <img
                src={deal.photo_url}
                alt={name}
                loading="lazy"
                className="w-full h-full object-cover"
                onError={() => setImgError(true)}
              />
            ) : (
              <span className="text-2xl">🎸</span>
            )}
          </div>
        </div>

        {/* Main info */}
        <div className="flex-1 min-w-0">
          <div className="flex items-start justify-between gap-2 mb-1">
            <div className="min-w-0">
              <h3 className="font-bold text-white text-base leading-tight truncate">{name}</h3>
              <div className="flex gap-2 mt-0.5">
                {deal.year && <span className="text-xs text-gray-500">{deal.year}</span>}
                {deal.location && <span className="text-xs text-gray-600">{deal.location}</span>}
              </div>
            </div>
            {deal.deal_label && (
              <span className={`text-xs font-bold px-2 py-1 rounded-md border flex-shrink-0 ${labelColor}`}>
                {deal.deal_label}
              </span>
            )}
          </div>

          {/* Tags */}
          <div className="flex gap-1.5 mb-2 flex-wrap">
            {deal.condition && (
              <span className={`text-xs px-2 py-0.5 rounded capitalize ${condColor}`}>
                {deal.condition}
              </span>
            )}
            {deal.category && (
              <span className="text-xs px-2 py-0.5 rounded bg-gray-800 text-gray-400 capitalize">
                {deal.category}
              </span>
            )}
            {deal.role && (
              <span className={`text-xs px-2 py-0.5 rounded ${roleColor}`}>
                {ROLE_ICONS[deal.role]} {deal.role}
              </span>
            )}
          </div>

          {/* Flags */}
          {(greenFlags.length > 0 || redFlags.length > 0) && (
            <div className="flex flex-wrap gap-1 mb-2">
              {greenFlags.slice(0, 2).map((f, i) => (
                <span key={i} className="text-xs bg-green-950 text-green-400 border border-green-900 rounded px-1.5 py-0.5">+{f}</span>
              ))}
              {redFlags.slice(0, 2).map((f, i) => (
                <span key={i} className="text-xs bg-red-950 text-red-400 border border-red-900 rounded px-1.5 py-0.5">-{f}</span>
              ))}
            </div>
          )}

          {/* Price */}
          <div className="flex items-end gap-3 flex-wrap">
            <div>
              <div className="text-xl font-bold text-white">{priceStr}</div>
              <div className="text-xs text-gray-500">CLP</div>
            </div>
            {deal.reference_price_fmt && (
              <div className="text-sm text-gray-500">
                <span className="line-through">{deal.reference_price_fmt}</span>
                <span className="text-xs ml-1">ref</span>
              </div>
            )}
            {pctDiscount !== null && (
              <span className={`text-sm font-semibold ${pctDiscount > 0 ? 'text-green-400' : 'text-red-400'}`}>
                {pctDiscount > 0 ? `-${pctDiscount}%` : `+${Math.abs(pctDiscount)}%`}
              </span>
            )}
          </div>
        </div>

        {/* Score */}
        <div className="flex flex-col items-center justify-center flex-shrink-0 w-14">
          {deal.deal_score !== null && deal.deal_score !== undefined ? (
            <>
              <div className={`text-3xl font-black ${
                deal.deal_score >= 40 ? 'text-green-400' :
                deal.deal_score >= 20 ? 'text-cyan-400' :
                deal.deal_score >= 0 ? 'text-amber-400' : 'text-red-400'
              }`}>
                {deal.deal_score}
              </div>
              <div className="w-full bg-gray-800 rounded-full h-1.5 mt-1">
                <div
                  className={`h-1.5 rounded-full ${barColor}`}
                  style={{ width: `${Math.max(0, Math.min(100, deal.deal_score))}%` }}
                />
              </div>
            </>
          ) : (
            <div className="text-gray-600 text-xs text-center">sin<br/>score</div>
          )}
        </div>
      </div>

      {/* Footer */}
      <div className="flex items-center gap-3 px-4 pb-3 pt-1 border-t border-gray-800">
        {deal.deal_narrative && (
          <button
            onClick={() => setShowNarrative(v => !v)}
            className="text-xs text-gray-500 hover:text-gray-300 transition-colors"
          >
            {showNarrative ? 'Ocultar análisis' : 'Ver análisis IA'}
          </button>
        )}
        <button
          onClick={onDelete}
          className="text-xs text-gray-700 hover:text-red-400 transition-colors ml-auto"
        >
          Eliminar
        </button>
      </div>

      {showNarrative && deal.deal_narrative && (
        <div className="px-4 pb-4">
          <p className="text-sm text-gray-400 bg-gray-800 rounded-lg p-3 italic leading-relaxed">
            {deal.deal_narrative}
          </p>
        </div>
      )}
    </div>
  )
}
