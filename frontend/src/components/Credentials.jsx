import { useState } from 'react'
import axios from 'axios'

const headers = { 'X-Radar-Settings': '1' }
const empty = { reverb_token: '', ebay_client_id: '', ebay_client_secret: '' }

export default function Credentials({ onSaved }) {
  const [values, setValues] = useState(empty)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState(false)
  const [checks, setChecks] = useState({})
  const update = e => setValues(v => ({ ...v, [e.target.name]: e.target.value }))
  const save = async e => {
    e.preventDefault(); setBusy(true); setNotice(''); setChecks({})
    try {
      await axios.put('/api/radar/credentials', values, { headers })
      setValues(empty); setError(false)
      setNotice('Claves guardadas en este equipo. Prueba la conexión y vuelve a ejecutar la búsqueda para obtener comparables.')
      onSaved()
    } catch (err) {
      setError(true)
      setNotice(typeof err.response?.data?.detail === 'string' ? err.response.data.detail : 'No se pudieron guardar las claves.')
    } finally { setBusy(false) }
  }
  const test = async provider => {
    setBusy(true)
    setChecks(c => ({ ...c, [provider]: { message: 'Verificando acceso…', ok: null } }))
    try {
      const { data } = await axios.post(`/api/radar/credentials/test/${provider}`, {}, { headers, timeout: 50000 })
      setChecks(c => ({ ...c, [provider]: data }))
    } catch {
      setChecks(c => ({ ...c, [provider]: { message: 'No se pudo verificar la conexión.', ok: false } }))
    } finally { setBusy(false) }
  }
  return <details className="credentials-panel">
    <summary>Configurar credenciales</summary>
    <p className="field-note">Ingresa las claves aquí. Se guardan en .env en este equipo, sin cifrado, y no se muestran al volver a abrir esta pantalla. Los campos vacíos conservan lo guardado.</p>
    <form onSubmit={save} autoComplete="off">
      <h4>eBay · Production</h4>
      <a className="credential-help" href="https://developer.ebay.com/my/keys" target="_blank" rel="noreferrer">Abrir Application Keys de eBay ↗</a>
      <label>App ID · Client ID<input name="ebay_client_id" type="password" value={values.ebay_client_id} onChange={update} autoComplete="new-password" maxLength={4096} spellCheck={false} /></label>
      <label>Cert ID · Client Secret<input name="ebay_client_secret" type="password" value={values.ebay_client_secret} onChange={update} autoComplete="new-password" maxLength={4096} spellCheck={false} /></label>
      <p className="field-note">Usa el juego de claves Production. No necesitas Dev ID ni tu contraseña de eBay.</p>
      <h4>Reverb · opcional</h4>
      <a className="credential-help" href="https://www.reverb-api.com/docs/authentication" target="_blank" rel="noreferrer">Cómo crear un token personal ↗</a>
      <label>Personal Access Token<input name="reverb_token" type="password" value={values.reverb_token} onChange={update} autoComplete="new-password" maxLength={4096} spellCheck={false} /></label>
      <button className="search-button" disabled={busy || !Object.values(values).some(v => v.trim())}>Guardar claves</button>
    </form>
    {notice && <p className={error ? 'credentials-error' : 'credentials-success'} role="status">{notice}</p>}
    <div className="credential-tests">{['ebay', 'reverb'].map(p => <div key={p}><button disabled={busy} onClick={() => test(p)}>Probar {p === 'ebay' ? 'eBay' : 'Reverb'}</button>{checks[p] && <p className={checks[p].ok === false ? 'credentials-error' : 'credentials-success'} role="status">{checks[p].message}</p>}</div>)}</div>
  </details>
}
