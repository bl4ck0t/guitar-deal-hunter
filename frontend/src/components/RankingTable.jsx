import { useEffect } from 'react'
import { FixedSizeList as List } from 'react-window'
import { useListingsStore } from '../store/useListingsStore'
import DealCard from './DealCard'

const ROW_HEIGHT = 220

function Row({ index, style, data }) {
  const listing = data[index]
  return (
    <div style={{ ...style, paddingBottom: 12 }}>
      <DealCard listing={listing} rank={index + 1} />
    </div>
  )
}

export default function RankingTable() {
  const { listings, isLoading, fetchListings } = useListingsStore()

  useEffect(() => {
    fetchListings()
  }, [])

  if (isLoading && listings.length === 0) {
    return (
      <div className="flex items-center justify-center py-20 text-gray-500">
        <div className="animate-spin mr-3 text-xl">⟳</div>
        Cargando...
      </div>
    )
  }

  if (listings.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-20 text-gray-600">
        <div className="text-5xl mb-4">🎸</div>
        <p className="text-lg">No hay listings todavía.</p>
        <p className="text-sm mt-1">Usa el panel de búsqueda para scrapear Facebook Marketplace.</p>
      </div>
    )
  }

  return (
    <div>
      <div className="text-sm text-gray-500 mb-3">
        {listings.length} resultado{listings.length !== 1 ? 's' : ''}
      </div>
      <List
        height={Math.min(window.innerHeight - 280, listings.length * ROW_HEIGHT)}
        itemCount={listings.length}
        itemSize={ROW_HEIGHT}
        itemData={listings}
        width="100%"
      >
        {Row}
      </List>
    </div>
  )
}
