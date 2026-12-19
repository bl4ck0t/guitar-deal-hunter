import { create } from 'zustand'
import axios from 'axios'

const api = axios.create({ baseURL: '/api' })

export const useDealsStore = create((set, get) => ({
  deals: [],
  filters: { category: 'all', role: 'all', sort: 'score' },
  isLoading: false,
  isAnalyzing: false,

  fetchDeals: async () => {
    const { filters } = get()
    set({ isLoading: true })
    try {
      const params = { sort: filters.sort, limit: 100 }
      if (filters.category !== 'all') params.category = filters.category
      if (filters.role !== 'all') params.role = filters.role
      const res = await api.get('/deals', { params })
      set({ deals: res.data })
    } catch (e) {
      console.error('fetchDeals error', e)
    } finally {
      set({ isLoading: false })
    }
  },

  submitDeal: async (rawText) => {
    set({ isAnalyzing: true })
    try {
      const res = await api.post('/deals', { raw_text: rawText })
      await get().fetchDeals()
      return res.data
    } catch (e) {
      console.error('submitDeal error', e)
      throw e
    } finally {
      set({ isAnalyzing: false })
    }
  },

  deleteDeal: async (id) => {
    await api.delete(`/deals/${id}`)
    set(state => ({ deals: state.deals.filter(d => d.id !== id) }))
  },

  setFilter: (key, value) => {
    set(state => ({ filters: { ...state.filters, [key]: value } }))
    get().fetchDeals()
  },
}))
