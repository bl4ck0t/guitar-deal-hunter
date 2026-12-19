import { useEffect, useState, useRef } from 'react'
import { useArsenalStore } from '../store/useArsenalStore'

const ROLES = [
  { value: 'lead', label: 'Lead', icon: '⚡' },
  { value: 'rhythm', label: 'Rhythm', icon: '🎵' },
  { value: 'metal', label: 'Metal', icon: '🤘' },
  { value: 'blues-jazz', label: 'Blues/Jazz', icon: '🎷' },
  { value: 'all-rounder', label: 'All-rounder', icon: '🌟' },
  { value: 'studio', label: 'Studio', icon: '🎙️' },
  { value: 'bass', label: 'Bass', icon: '🔊' },
  { value: 'acoustic', label: 'Acoustic', icon: '🌿' },
]

const ROLE_COLORS = {
  lead: 'bg-yellow-900 text-yellow-300 border-yellow-800',
  rhythm: 'bg-blue-900 text-blue-300 border-blue-800',
  metal: 'bg-red-900 text-red-300 border-red-800',
  'blues-jazz': 'bg-purple-900 text-purple-300 border-purple-800',
  'all-rounder': 'bg-green-900 text-green-300 border-green-800',
  studio: 'bg-cyan-900 text-cyan-300 border-cyan-800',
  bass: 'bg-orange-900 text-orange-300 border-orange-800',
  acoustic: 'bg-emerald-900 text-emerald-300 border-emerald-800',
}

export default function ArsenalWidget() {
  const {
    guitars, isLoading, isAdding, previewPhoto, isLoadingPhoto,
    fetchArsenal, fetchPreviewPhoto, addGuitar, removeGuitar, clearPreview,
  } = useArsenalStore()

  const [showForm, setShowForm] = useState(false)
  const [name, setName] = useState('')
  const [role, setRole] = useState('lead')
  const [notes, setNotes] = useState('')
  const debounceRef = useRef(null)

  useEffect(() => { fetchArsenal() }, [])

  const handleNameChange = (val) => {
    setName(val)
    clearTimeout(debounceRef.current)
    if (val.trim().length > 3) {
      debounceRef.current = setTimeout(() => fetchPreviewPhoto(val), 800)
    } else {
      clearPreview()
    }
  }

  const handleAdd = async () => {
    if (!name.trim()) return
    await addGuitar(name.trim(), role, notes.trim() || undefined)
    setName(''); setRole('lead'); setNotes('')
    setShowForm(false)
  }

  const handleCancel = () => {
    setShowForm(false)
    setName(''); setRole('lead'); setNotes('')
    clearPreview()
  }

  return (
    <div className="bg-gray-900 border border-gray-800 rounded-2xl p-5 flex flex-col gap-4 h-fit sticky top-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-bold text-white">Mi Arsenal</h2>
          <p className="text-xs text-gray-500">{guitars.length} guitarra{guitars.length !== 1 ? 's' : ''}</p>
        </div>
        <button
          onClick={() => showForm ? handleCancel() : setShowForm(true)}
          className="text-sm bg-gray-800 hover:bg-gray-700 text-white px-3 py-1.5 rounded-lg transition-colors"
        >
          {showForm ? 'Cancelar' : '+ Agregar'}
        </button>
      </div>

      {/* Add form */}
      {showForm && (
        <div className="bg-gray-800 rounded-xl p-4 flex flex-col gap-3">
          <div>
            <label className="text-xs text-gray-400 mb-1 block">Nombre de la guitarra</label>
            <input
              value={name}
              onChange={e => handleNameChange(e.target.value)}
              placeholder="Ej: Fender Stratocaster American Standard"
              className="w-full bg-gray-700 text-white text-sm rounded-lg px-3 py-2 border border-gray-600 focus:border-gray-400 outline-none"
              autoFocus
            />
          </div>

          {/* Photo preview */}
          <div className="h-32 rounded-lg overflow-hidden bg-gray-700 flex items-center justify-center relative">
            {isLoadingPhoto ? (
              <span className="text-xs text-gray-500">Buscando foto...</span>
            ) : previewPhoto ? (
              <img
                src={previewPhoto}
                alt={name}
                className="w-full h-full object-cover"
                onError={e => { e.target.style.display = 'none' }}
              />
            ) : (
              <div className="flex flex-col items-center gap-1">
                <span className="text-4xl">🎸</span>
                <span className="text-xs text-gray-600">La foto se busca automáticamente</span>
              </div>
            )}
          </div>

          {/* Role picker */}
          <div>
            <label className="text-xs text-gray-400 mb-1.5 block">Rol</label>
            <div className="grid grid-cols-2 gap-1.5">
              {ROLES.map(r => (
                <button
                  key={r.value}
                  onClick={() => setRole(r.value)}
                  className={`text-xs px-2 py-2 rounded-lg border text-left transition-all ${
                    role === r.value
                      ? (ROLE_COLORS[r.value] || 'bg-white text-black border-white')
                      : 'bg-gray-700 text-gray-400 border-gray-600 hover:border-gray-400'
                  }`}
                >
                  {r.icon} {r.label}
                </button>
              ))}
            </div>
          </div>

          <input
            value={notes}
            onChange={e => setNotes(e.target.value)}
            placeholder="Notas (opcional)"
            className="w-full bg-gray-700 text-white text-sm rounded-lg px-3 py-2 border border-gray-600 focus:border-gray-400 outline-none"
          />

          <button
            onClick={handleAdd}
            disabled={!name.trim() || isAdding}
            className="bg-white text-black font-semibold text-sm py-2.5 rounded-lg hover:bg-gray-100 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {isAdding ? 'Agregando...' : 'Agregar al arsenal'}
          </button>
        </div>
      )}

      {/* Guitar list */}
      <div className="flex flex-col gap-3">
        {isLoading ? (
          <div className="text-center text-gray-600 text-sm py-8">Cargando...</div>
        ) : guitars.length === 0 ? (
          <div className="text-center py-10">
            <div className="text-4xl mb-2">🎸</div>
            <p className="text-sm text-gray-600">Tu arsenal está vacío.</p>
            <p className="text-xs text-gray-700 mt-1">Agrega tu primera guitarra arriba.</p>
          </div>
        ) : (
          guitars.map(g => (
            <GuitarItem key={g.id} guitar={g} onRemove={() => removeGuitar(g.id)} />
          ))
        )}
      </div>
    </div>
  )
}

function GuitarItem({ guitar, onRemove }) {
  const [imgError, setImgError] = useState(false)

  return (
    <div className="flex gap-3 items-center group">
      <div className="w-14 h-14 rounded-lg overflow-hidden bg-gray-800 flex-shrink-0 flex items-center justify-center">
        {guitar.photo_url && !imgError ? (
          <img
            src={guitar.photo_url}
            alt={guitar.name}
            className="w-full h-full object-cover"
            onError={() => setImgError(true)}
          />
        ) : (
          <span className="text-xl">🎸</span>
        )}
      </div>
      <div className="flex-1 min-w-0">
        <p className="text-sm font-semibold text-white truncate">{guitar.name}</p>
        <div className="mt-0.5">
          <RoleLabel role={guitar.role} />
        </div>
        {guitar.notes && (
          <p className="text-xs text-gray-500 mt-0.5 truncate">{guitar.notes}</p>
        )}
      </div>
      <button
        onClick={onRemove}
        className="opacity-0 group-hover:opacity-100 text-gray-600 hover:text-red-400 transition-all text-sm flex-shrink-0"
      >
        ✕
      </button>
    </div>
  )
}

function RoleLabel({ role }) {
  const r = ROLES.find(x => x.value === role)
  const color = ROLE_COLORS[role] || 'bg-gray-700 text-gray-400 border-gray-600'
  return (
    <span className={`text-xs px-1.5 py-0.5 rounded border ${color}`}>
      {r?.icon} {r?.label || role}
    </span>
  )
}
