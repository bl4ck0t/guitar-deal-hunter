import { useEffect, useRef, useState } from 'react'
import axios from 'axios'
import './radar.css'
import './comparisons.css'
import ComparableCards from './ComparableCards'

const money = value => value == null ? '—' : new Intl.NumberFormat('es-CL', { style: 'currency', currency: 'CLP', maximumFractionDigits: 0 }).format(value)
const message = error => {
  const detail = error.response?.data?.detail
  return typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map(x => x.msg).join(' · ') : 'No se pudo conectar al servidor.'
}
const states = { queued: 'En cola', running: 'Buscando y comparando', completed: 'Completada', failed: 'Requiere atención' }

export default function Radar() {
  const [config, setConfig] = useState({ categories: [], providers: {} })
  const [form, setForm] = useState({ query: '', category: 'guitars', city: 'santiago', min_price: 10000, max_price: 3000000, pages: 3, usd_clp: '', reserve_pct: 15, repair_clp: 0 })
  const [runs, setRuns] = useState([])
  const [listings, setListings] = useState([])
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [onlyRanked, setOnlyRanked] = useState(false)
  const [detail, setDetail] = useState(null)
  const dialogRef = useRef(null)

  useEffect(() => {
    axios.get('/api/radar/config').then(r => setConfig(r.data)).catch(e => setError(message(e)))
  }, [])

  useEffect(() => {
    let alive = true
    const refresh = async () => {
      try {
        const [history, items] = await Promise.all([
          axios.get('/api/radar/runs'),
          axios.get('/api/radar/listings', { params: { category: form.category, ...(selected ? { run_id: selected } : {}) } }),
        ])
        if (alive) { setRuns(history.data); setListings(items.data) }
      } catch (e) { if (alive) setError(message(e)) }
      finally { if (alive) setLoading(false) }
    }
    refresh()
    const timer = setInterval(refresh, 4000)
    return () => { alive = false; clearInterval(timer) }
  }, [form.category, selected])

  useEffect(() => {
    if (!detail) return
    const previous = document.activeElement
    const onKey = e => {
      if (e.key === 'Escape') setDetail(null)
      if (e.key === 'Tab') {
        const elements = dialogRef.current?.querySelectorAll('button, a[href]')
        if (!elements?.length) return
        const first = elements[0], last = elements[elements.length - 1]
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus() }
        if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => { window.removeEventListener('keydown', onKey); previous?.focus() }
  }, [detail])

  const update = e => setForm(f => ({ ...f, [e.target.name]: e.target.type === 'number' ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value }))
  const active = runs.some(r => ['queued', 'running'].includes(r.status))
  const start = async e => {
    e.preventDefault(); setBusy(true); setError('')
    try {
      const { data } = await axios.post('/api/radar/search', form)
      setSelected(data.id)
      setRuns(r => [{ ...data, request: form, result: {} }, ...r])
    } catch (e) { setError(message(e)) }
    finally { setBusy(false) }
  }
  const ranked = listings.filter(x => x.assessment.score != null)
  const visible = onlyRanked ? ranked : listings
  const current = runs.find(r => r.id === selected) || runs[0]

  return <div className="radar">
    <div className="radar-intro"><div><p className="eyebrow">MARKETPLACE → EVIDENCIA → OPORTUNIDADES</p><h1>Encuentra tu próxima<br /><em>buena compra.</em></h1><p>Un radar local. Precios globales. Decisiones con contexto.</p></div><div className="radar-badge"><span /> RADAR DE MERCADO <small>CLP · Chile</small></div></div>
    <div className="radar-layout">
      <aside>
        <form className="radar-panel search-form" onSubmit={start}>
          <div className="section-title"><span className="step">01</span><h2>Configura tu búsqueda</h2></div>
          <label>Categoría<select name="category" value={form.category} onChange={e => { update(e); setSelected('') }}>{(config.categories.length ? config.categories : [{ id: 'guitars', name: 'Guitarras' }]).map(c => <option value={c.id} key={c.id}>{c.name}</option>)}</select></label>
          <label>Marca y modelo<input name="query" value={form.query} onChange={update} placeholder="Fender Player Stratocaster" required minLength={3} maxLength={120} /></label>
          <p className="field-note">Sé específico: serie y variante ayudan a evitar comparaciones equivocadas.</p>
          <label>Ciudad en Marketplace<input name="city" value={form.city} onChange={update} required pattern="[a-zA-Z0-9-]{2,60}" /></label>
          <div className="field-pair"><label>Desde · CLP<input type="number" name="min_price" value={form.min_price} onChange={update} min={1} required /></label><label>Hasta · CLP<input type="number" name="max_price" value={form.max_price} onChange={update} min={form.min_price || 1} max={100000000} required /></label></div>
          <div className="search-divider" />
          <label>Tipo de cambio · CLP por USD<input name="usd_clp" type="number" value={form.usd_clp} onChange={update} min={1} max={100000} step="0.01" placeholder="Ingresa el cambio que usarás" required /></label>
          <details className="advanced"><summary>Ajustes de valoración</summary><label>Reserva sobre referencia · %<input type="number" name="reserve_pct" value={form.reserve_pct} onChange={update} min={0} max={70} step="0.1" required /></label><label>Reparación estimada · CLP<input type="number" name="repair_clp" value={form.repair_clp} onChange={update} min={0} max={10000000} required /></label><label>Pasadas de scroll<input type="number" name="pages" value={form.pages} onChange={update} min={1} max={8} required /></label><p className="field-note">La reserva reduce el precio publicado de referencia para una comparación más conservadora. No incluye envío ni impuestos de importación.</p></details>
          <button className="search-button" disabled={busy || active}>{busy || active ? 'Búsqueda en curso…' : 'Buscar oportunidades →'}</button>
          <p className="field-note">Modo público: sin login, cookies guardadas ni claves de API.</p>
        </form>
        <div className="radar-panel connections"><h3>Fuentes de referencia</h3>{['reverb', 'ebay'].map(p => <div key={p}><strong>{p === 'ebay' ? 'eBay' : 'Reverb'}</strong><span className="connected">Lectura pública · sin cuenta</span></div>)}<p className="field-note">Precios publicados de usados, no ventas cerradas.</p><p className="field-note">Si una fuente bloquea el acceso anónimo, se indica en el resultado. No se usan las claves ni sesiones guardadas.</p></div>
      </aside>
      <section className="radar-results">
        <div className="radar-metrics"><div><span>ANUNCIOS</span><strong>{listings.length.toString().padStart(2, '0')}</strong></div><div><span>CON EVIDENCIA</span><strong>{ranked.length.toString().padStart(2, '0')}</strong></div><div><span>MEJOR DIFERENCIA</span><strong className="mint">{ranked.length ? `${Math.max(...ranked.map(r => r.assessment.discount_pct))}%` : '—'}</strong></div></div>
        {error && <div className="radar-error" role="alert">{error}<button onClick={() => setError('')} aria-label="Cerrar error">×</button></div>}
        {current && <div className={`run-status ${current.status === 'failed' ? 'failed' : ''}`} role="status"><strong>{states[current.status]}</strong><span>{current.error || `${current.request.query}${current.status === 'completed' ? ` · ${current.result.accepted} anuncios coincidentes de ${current.result.found}` : ' · puede tardar unos minutos'}`}</span>{current.result.providers?.filter(p => p.status !== 'ok').map(p => <small key={p.source}>{p.source}: {p.message} {p.search_url && <a href={p.search_url} target="_blank" rel="noreferrer" style={{textDecoration: 'underline'}}>Abrir búsqueda pública ↗</a>}</small>)}</div>}
        <div className="results-toolbar"><div><p className="eyebrow">TU SELECCIÓN</p><h2>Oportunidades</h2></div><label className="ranked-toggle"><input type="checkbox" checked={onlyRanked} onChange={e => setOnlyRanked(e.target.checked)} /> Solo con ranking</label></div>
        <select className="history-select" aria-label="Filtrar por búsqueda" value={selected} onChange={e => setSelected(e.target.value)}><option value="">Todas las búsquedas de esta categoría</option>{runs.filter(r => r.request.category === form.category).map(r => <option key={r.id} value={r.id}>{r.request.query} · {states[r.status]}{r.created_at ? ` · ${new Date(r.created_at + (r.created_at.endsWith('Z') ? '' : 'Z')).toLocaleString('es-CL')}` : ''}</option>)}</select>
        {loading ? <div className="radar-empty">Cargando radar…</div> : visible.length === 0 ? <div className="radar-empty"><div className="radar-target">◎</div><h3>{active ? 'Explorando el mercado' : 'Tu próxima oportunidad empieza aquí'}</h3><p>{active ? 'Estamos reuniendo anuncios y referencias. Los resultados aparecerán al terminar.' : 'Busca una marca y modelo. Verás los anuncios junto con los precios que respaldan cada evaluación.'}</p><span>Sin comparables suficientes, el anuncio queda sin puntuar.</span></div> : <div className="opportunity-list">{visible.map((row, i) => <article className="opportunity" key={row.id}>
          <div className="opportunity-image">{row.image_url ? <img src={row.image_url} alt={row.title} onError={e => { e.currentTarget.style.display = 'none' }} /> : <span>Sin foto</span>}<b>#{i + 1}</b></div>
          <div className="opportunity-body"><div className="opportunity-top"><span>FACEBOOK MARKETPLACE</span><span>Confianza {row.assessment.confidence}</span></div><h3><a href={row.listing_url} target="_blank" rel="noreferrer">{row.title} ↗</a></h3><p>{row.location || 'Ubicación sin verificar'} · {new Date(row.observed_at).toLocaleDateString('es-CL')}</p><div className="price-row"><div><small>PRECIO PUBLICADO</small><strong>{money(row.price_clp)}</strong></div><div><small>REFERENCIA MEDIANA</small><strong>{money(row.assessment.reference_clp)}</strong></div><div className="score"><small>PUNTUACIÓN</small><strong>{row.assessment.score ?? '—'}<small>{row.assessment.score != null ? '/100' : ''}</small></strong></div></div><button className="evidence-button" onClick={() => setDetail(row)}>Ver evidencia · {row.comparables.length} comparables →</button></div>
        </article>)}</div>}
        {current?.result?.comparables?.length > 0 && listings.length === 0 && <ComparableCards listing={{ comparables: current.result.comparables, usd_clp: current.request.usd_clp, price_clp: null }} />}<p className="ranking-note">Ordenado por diferencia conservadora, ponderada por confianza. Verifica modelo, estado y autenticidad antes de comprar.</p>
      </section>
    </div>
    {detail && <div className="evidence-overlay" onClick={() => setDetail(null)}><section ref={dialogRef} className="evidence-dialog" role="dialog" aria-modal="true" aria-label="Evidencia de precio" onClick={e => e.stopPropagation()}><button className="close-evidence" autoFocus onClick={() => setDetail(null)}>Cerrar ×</button><p className="eyebrow">DETRÁS DEL RANKING</p><h2>{detail.title}</h2><p>{detail.assessment.reason}</p><div className="evidence-summary"><p>Referencia: <b>{money(detail.assessment.reference_clp)}</b></p><p>Diferencia conservadora: <b>{money(detail.assessment.savings_clp)}</b></p><p>Cambio aplicado: <b>{detail.usd_clp} CLP/USD</b></p><p>Reserva: <b>{detail.assessment.reserve_pct ?? '—'}%</b> · Reparaciones: <b>{money(detail.assessment.repair_clp)}</b></p></div><p className="field-note">Coincidencia por palabras de marca/modelo, pendiente de revisión humana. Valores extremos pueden excluirse del cálculo. Referencia internacional sin transporte ni impuestos.</p><ComparableCards listing={detail} /></section></div>}
  </div>
}
