import { computed, reactive, shallowRef, ref, watch } from 'vue'
import { mapSelection } from './mapSelection.js'

// The map may inspect an on-demand result while the regular forecast changes.
// Its selection must never be passed to the route planner or replay controller.
export function useDownscaleView({ times, frame, onError, onSource }) {
  const job = shallowRef(null)
  const options = shallowRef(null)
  const selection = reactive({ source: 'custom', level: '', validTime: '' })
  const selected = computed(() => options.value && mapSelection({ ...selection, source: 'wrf' }, options.value))
  const rendered = shallowRef(null)
  const loading = ref(false)
  const fields = computed(() => rendered.value?.fields)
  const key = computed(() => rendered.value?.key || '')
  const current = computed(() => rendered.value && rendered.value.selected === selected.value)
  let request
  function stop() {
    request?.abort()
    request = undefined
    loading.value = false
  }
  function exit() {
    stop()
    job.value = null
    options.value = null
    rendered.value = null
  }
  watch(() => [selection.level, selection.validTime], stop, { flush: 'sync' })
  watch(() => selection.source, source => {
    if (!job.value || source === 'custom') return
    exit()
    onSource(source)
  }, { flush: 'sync' })
  async function load() {
    const target = selected.value
    if (!job.value || !target) return false
    stop()
    const id = job.value.job_id
    request = new AbortController()
    const { signal } = request
    loading.value = true
    try {
      const next = await frame(id, target, signal)
      if (signal.aborted || target !== selected.value) return false
      rendered.value = { fields: next, key: `custom:${id}:${target.forecastMinutes}:${target.level}`, selected: target }
      return true
    } catch (reason) {
      if (!signal.aborted) onError(reason)
      return false
    } finally {
      if (!signal.aborted) loading.value = false
    }
  }
  async function open(result, level) {
    if (result?.status !== 'completed') return false
    stop()
    request = new AbortController()
    const { signal } = request
    loading.value = true
    try {
      const data = await times(result.job_id, signal)
      if (signal.aborted) return false
      const first = data.valid_times?.find(row => Date.parse(row.valid_time.replace(' UTC', ':00Z').replace(' ', 'T'))
        + 600000 > Date.now()) ?? data.valid_times?.[0]
      if (!first || !data.levels?.length) throw Error('自定义风场没有可用时次或高度。')
      selection.source = 'custom'
      selection.level = [level, '100m AGL'].find(value => data.levels.includes(value)) || data.levels[0]
      selection.validTime = first.label
      options.value = data
      rendered.value = null
      job.value = result
      return load()
    } catch (reason) {
      if (!signal.aborted) onError(reason)
      return false
    } finally {
      if (!signal.aborted && request?.signal === signal) loading.value = false
    }
  }
  return { job, options, selection, fields, key, current, loading, open, load, exit }
}
