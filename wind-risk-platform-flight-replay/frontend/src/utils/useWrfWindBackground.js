import { computed, shallowRef, watch } from 'vue'
import { getTimes, getWindField } from '../api.js'
import { GFS_CHECK_INTERVAL_MS } from './gfsUpdates.js'
import { gfsBackgroundSelection } from './wrfWindBackground.js'

export function useWrfWindBackground(target, { requestTimes = getTimes, requestFrame = getWindField } = {}) {
  const state = shallowRef(null)
  let catalogue, refreshAt = 0

  watch(() => target.value?.key, (key, _previous, onCleanup) => {
    state.value = null
    if (!key) return
    const requested = target.value
    const controller = new AbortController()
    const { signal } = controller
    let timer
    onCleanup(() => { clearTimeout(timer); controller.abort() })

    const loadCatalogue = async () => {
      const data = await requestTimes('gfs', signal, { autoDownload: false })
      if (!signal.aborted) {
        catalogue = data
        refreshAt = Date.now() + GFS_CHECK_INTERVAL_MS
      }
    }
    const loadFrame = (selection) => selection
      ? requestFrame(selection, requested.bbox, { signal, background: true }) : null

    const load = async () => {
      try {
        if (Date.now() >= refreshAt) await loadCatalogue()
        if (signal.aborted) return
        const selection = gfsBackgroundSelection(catalogue, requested)
        let fields
        try {
          fields = await loadFrame(selection)
        } catch (error) {
          if (signal.aborted || error.response?.status !== 409) throw error
          await loadCatalogue()
          const updated = gfsBackgroundSelection(catalogue, requested)
          if (signal.aborted) return
          if (updated?.mapRevision !== selection.mapRevision) fields = await loadFrame(updated)
        }
        if (signal.aborted) return
        const meta = fields?.wind.metadata
        const exact = meta?.source_type === 'gfs' && meta.level === requested.level && Date.parse(meta.valid_time) === requested.hour
        if (exact && meta.frame_id === state.value?.fields?.wind.metadata.frame_id) return
        state.value = { key, fields: exact ? fields : null }
      } catch {
        if (!signal.aborted) state.value = { key, fields: null }
      } finally {
        const remaining = refreshAt - Date.now()
        if (!signal.aborted) timer = setTimeout(load, remaining > 0 ? remaining : GFS_CHECK_INTERVAL_MS)
      }
    }
    timer = setTimeout(load, 120)
  }, { immediate: true })

  return computed(() => {
    const key = target.value?.key
    if (!key) return null
    if (state.value?.key !== key) return { status: 'loading' }
    return { status: state.value.fields ? 'ready' : 'missing', fields: state.value.fields }
  })
}
