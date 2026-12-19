import { create } from 'zustand'
import axios from 'axios'

const api = axios.create({ baseURL: '/api' })

export const useListingsStore = create((set, get) => ({
  listings: [],
  filters: {
    search_term: '',
    category: 'all',
    min_score: 0,
    sort: 'score',
  },
  isLoading: false,
  isScraping: false,
  enrichmentProgress: null,
  selectedListing: null,
  stats: null,

  fetchListings: async () => {
    const { filters } = get()
    set({ isLoading: true })
    try {
      const params = {}
      if (filters.search_term) params.search_term = filters.search_term
      if (filters.category && filters.category !== 'all') params.category = filters.category
      if (filters.min_score > 0) params.min_score = filters.min_score
      params.limit = 100

      const res = await api.get('/listings', { params })
      let data = res.data

      if (filters.sort === 'price_asc') {
        data = [...data].sort((a, b) => a.price_clp - b.price_clp)
      } else if (filters.sort === 'price_desc') {
        data = [...data].sort((a, b) => b.price_clp - a.price_clp)
      } else if (filters.sort === 'date') {
        data = [...data].sort((a, b) => new Date(b.scraped_at) - new Date(a.scraped_at))
      }

      set({ listings: data })
    } catch (e) {
      console.error('fetchListings error', e)
    } finally {
      set({ isLoading: false })
    }
  },

  scrapeNew: async (searchTerm, scrollCount = 3) => {
    set({ isScraping: true, enrichmentProgress: '1/4 Abriendo browser...' })
    try {
      set({ enrichmentProgress: '2/4 Scrapeando listings...' })
      const res = await api.post('/scrape', { search_term: searchTerm, scroll_count: scrollCount })
      set({ enrichmentProgress: '3/4 Consultando Reverb y MercadoLibre...' })

      const pollId = setInterval(async () => {
        await get().fetchListings()
      }, 3000)

      setTimeout(() => {
        clearInterval(pollId)
        set({ enrichmentProgress: '4/4 Analizando con IA...' })
        setTimeout(() => {
          set({ isScraping: false, enrichmentProgress: null })
          get().fetchListings()
        }, 5000)
      }, 30000)

      return res.data
    } catch (e) {
      console.error('scrapeNew error', e)
      set({ isScraping: false, enrichmentProgress: null })
      throw e
    }
  },

  setFilter: (key, value) => {
    set(state => ({ filters: { ...state.filters, [key]: value } }))
    get().fetchListings()
  },

  setSelectedListing: async (id) => {
    if (!id) {
      set({ selectedListing: null })
      return
    }
    try {
      const res = await api.get(`/listings/${id}`)
      set({ selectedListing: res.data })
    } catch (e) {
      console.error('setSelectedListing error', e)
    }
  },

  deleteListing: async (id) => {
    await api.delete(`/listings/${id}`)
    set(state => ({ listings: state.listings.filter(l => l.id !== id) }))
  },

  enrichListing: async (id) => {
    const res = await api.post(`/listings/${id}/enrich`)
    set(state => ({
      listings: state.listings.map(l => l.id === id ? { ...l, ...res.data } : l),
    }))
    return res.data
  },

  fetchStats: async () => {
    try {
      const res = await api.get('/listings/stats')
      set({ stats: res.data })
    } catch (e) {
      console.error('fetchStats error', e)
    }
  },
}))
