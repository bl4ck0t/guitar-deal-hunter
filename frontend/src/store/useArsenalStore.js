import { create } from 'zustand'
import axios from 'axios'

const api = axios.create({ baseURL: '/api' })

export const useArsenalStore = create((set, get) => ({
  guitars: [],
  isLoading: false,
  isAdding: false,
  previewPhoto: null,
  isLoadingPhoto: false,

  fetchArsenal: async () => {
    set({ isLoading: true })
    try {
      const res = await api.get('/arsenal')
      set({ guitars: res.data })
    } catch (e) {
      console.error('fetchArsenal error', e)
    } finally {
      set({ isLoading: false })
    }
  },

  fetchPreviewPhoto: async (name) => {
    if (!name.trim()) { set({ previewPhoto: null }); return }
    set({ isLoadingPhoto: true, previewPhoto: null })
    try {
      const res = await api.get('/arsenal/preview-photo', { params: { name } })
      set({ previewPhoto: res.data.photo_url })
    } catch (e) {
      console.error('fetchPreviewPhoto error', e)
    } finally {
      set({ isLoadingPhoto: false })
    }
  },

  addGuitar: async (name, role, notes) => {
    set({ isAdding: true })
    try {
      const res = await api.post('/arsenal', { name, role, notes: notes || undefined })
      set(state => ({ guitars: [res.data, ...state.guitars], previewPhoto: null }))
      return res.data
    } catch (e) {
      console.error('addGuitar error', e)
      throw e
    } finally {
      set({ isAdding: false })
    }
  },

  removeGuitar: async (id) => {
    await api.delete(`/arsenal/${id}`)
    set(state => ({ guitars: state.guitars.filter(g => g.id !== id) }))
  },

  clearPreview: () => set({ previewPhoto: null }),
}))
