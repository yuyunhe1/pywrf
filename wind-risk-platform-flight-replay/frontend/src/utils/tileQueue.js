// Route polling, session heartbeats and wind frames use the same origin as
// the basemap. Keep slow tile downloads from taking every HTTP connection.
export function createTileQueue(limit = 3) {
  const pending = new Map(), active = new Set()
  const pump = () => {
    while (pending.size && active.size < limit) {
      const [tile, { url, done }] = pending.entries().next().value
      pending.delete(tile)
      active.add(tile)
      const finish = error => {
        if (!active.delete(tile)) return
        tile.onload = tile.onerror = null
        queueMicrotask(pump)
        done(error, tile)
      }
      tile.onload = () => finish(null)
      tile.onerror = finish
      tile.src = url
    }
  }
  return {
    add(tile, url, done) {
      tile.alt = ''
      tile.decoding = 'async'
      tile.fetchPriority = 'low'
      pending.set(tile, { url, done })
      pump()
      return tile
    },
    remove(tile) {
      pending.delete(tile)
      if (active.delete(tile)) {
        tile.onload = tile.onerror = null
        tile.removeAttribute('src')
        // Leaflet may be discarding an entire zoom level in this turn.
        queueMicrotask(pump)
      }
    },
  }
}
