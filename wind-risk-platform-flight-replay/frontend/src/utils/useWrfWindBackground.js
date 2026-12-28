import { computed, shallowRef, watch } from 'vue'
import { getTimes, getWindField } from '../api.js'
import { GFS_CHECK_INTERVAL_MS } from './gfsUpdates.js'
import { gfsBackgroundSelection, isGfsBackgroundFrame } from './wrfWindBackground.js'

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
    const loadFrame = async selection => {
      if (!selection || signal.aborted) return null
      const fields = await requestFrame(selection, requested.bbox, { signal, background: true })
      return isGfsBackgroundFrame(fields, selection, requested) ? fields : null
    }

    const unavailableForecast = error => {
      const status = error.response?.status
      const detail = error.response?.data?.detail
      return [400, 404, 409, 410].includes(status)
        || (status === 503 && /找不到 cycle=/.test(detail?.message || ''))
    }
    const loadCurrentRevision = async options => {
      const selection = gfsBackgroundSelection(catalogue, requested, options)
      try {
        return await loadFrame(selection)
      } catch (error) {
        if (signal.aborted || error.response?.status !== 409) throw error
        await loadCatalogue()
        if (signal.aborted) return null
        const renewed = gfsBackgroundSelection(catalogue, requested, options)
        if (renewed?.mapRevision !== selection?.mapRevision) return loadFrame(renewed)
        throw error
      }
    }
    const loadCustomBackground = async () => {
      try {
        const fields = await loadCurrentRevision({ forcing: true })
        if (fields || signal.aborted) return fields
      } catch (error) {
        if (signal.aborted) return null
        if (!unavailableForecast(error)) throw error
      }
      const forcing = gfsBackgroundSelection(catalogue, requested, { forcing: true })
      const alternative = gfsBackgroundSelection(catalogue, requested)
      return alternative && alternative.cycle !== forcing?.cycle ? loadFrame(alternative) : null
    }

    const load = async () => {
      try {
        if (Date.now() >= refreshAt) await loadCatalogue()
        if (signal.aborted) return
        const fields = requested.forcingCycle ? await loadCustomBackground() : await loadCurrentRevision()
        if (signal.aborted) return
        const meta = fields?.wind.metadata
        const displayed = state.value?.fields?.wind.metadata
        if (meta?.frame_id && meta.frame_id === displayed?.frame_id && meta.forecast_revision === displayed.forecast_revision) return
        state.value = { key, fields: fields || null }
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
