const clp = value => new Intl.NumberFormat('es-CL', { style: 'currency', currency: 'CLP', maximumFractionDigits: 0 }).format(value)

export default function ComparableCards({ listing }) {
  const sorted = [...listing.comparables].sort((a, b) => a.price_usd - b.price_usd)
  const prices = sorted.map(c => c.price_usd)
  const middle = Math.floor(prices.length / 2)
  const median = prices.length ? (prices.length % 2 ? prices[middle] : (prices[middle - 1] + prices[middle]) / 2) : null
  return <div className="international-comparables"><h3>Publicaciones internacionales</h3><p className="field-note">De menor a mayor precio. Diferencia directa respecto al anuncio de Facebook, antes de reserva, reparación, envío e impuestos.</p>
    {sorted.map(c => {
      const converted = c.price_usd * listing.usd_clp
      const difference = listing.price_clp > 0 ? Math.round((1 - listing.price_clp / converted) * 100) : null
      const excluded = c.price_usd < median * .5 || c.price_usd > median * 1.5
      return <article className="international-card" key={c.url}>
        <div className="international-photo">{c.image_url ? <img src={c.image_url} alt={c.title} loading="lazy" onError={e => { e.currentTarget.style.display = 'none' }} /> : <span>Sin foto</span>}</div>
        <div className="international-body"><div className="international-source"><span>{c.source === 'ebay' ? 'eBay' : 'Reverb'} · precio publicado</span><span>{excluded ? 'Fuera del rango de referencia' : 'Coincidencia por título'}</span></div>
          <h4><a href={c.url} target="_blank" rel="noreferrer">{c.title} ↗</a></h4>
          <p>{c.summary || `Estado declarado: ${c.condition || 'sin informar'}. Ubicación: ${c.location || 'sin informar'}.`}</p>
          {(c.brand || c.model) && <p>Modelo declarado: {[c.brand, c.model].filter(Boolean).join(' ')}</p>}
          {c.description_excerpt && <details><summary>Extracto de la publicación</summary><p>{c.description_excerpt}</p></details>}
          <div className="international-prices"><div><small>PRECIO INTERNACIONAL</small><strong>US$ {c.price_usd.toLocaleString('es-CL')}</strong><span>{clp(converted)}</span></div><div><small>FACEBOOK VS. ESTE ANUNCIO</small><strong>{difference == null ? 'Sin anuncio local' : `${Math.abs(difference)}% ${difference >= 0 ? 'menor' : 'mayor'}`}</strong><span>{difference == null ? 'Referencia internacional' : `${clp(listing.price_clp)} local`}</span></div></div>
          <p className="international-note">{c.shipping_note || 'Envío a Chile e impuestos no cotizados.'} Consultado el {new Date(c.fetched_at).toLocaleDateString('es-CL')}.</p>
        </div>
      </article>
    })}
    {!sorted.length && <p className="field-note">Aún no hay publicaciones internacionales legibles. Revisa el estado de acceso público de las fuentes.</p>}
  </div>
}
