export function mapSelection(selection, options) {
  if (!selection.source || options.source?.toLowerCase().split(' ')[0] !== selection.source ||
      !options.levels?.includes(selection.level)) return null
  const row = options.valid_times?.find(item => item.label === selection.validTime)
  if (!row?.cycle || !Number.isFinite(row.forecast_hour)) return null
  return {
    source:selection.source, level:selection.level, validTime:row.label, cycle:row.cycle,
    forecastHour:row.forecast_hour, forecastMinutes:row.forecast_minutes ?? Math.round(row.forecast_hour*60),
    mapRevision:options.forecast_revision,
  }
}

// A previous A request can finish after switching A → B → A. Only the current
// request can publish a catalogue (including the revision used for map frames).
export async function waitForMapSelection(signal, delay) {
  if (delay && !signal.aborted) {
    await new Promise(resolve => {
      const stop = () => { clearTimeout(timer); resolve() }
      const timer = setTimeout(() => { signal.removeEventListener('abort', stop); resolve() }, delay)
      signal.addEventListener('abort', stop, { once:true })
    })
  }
  return !signal.aborted
}

export function createMapCatalogueLoader(load) {
  let pending
  return {
    cancel() { pending?.abort(); pending = undefined },
    async fetch(source, { settleMs = 0 } = {}) {
      pending?.abort()
      const controller = new AbortController()
      pending = controller
      try {
        if (!await waitForMapSelection(controller.signal,settleMs)) return null
        const data = await load(source, controller.signal)
        return controller.signal.aborted ? null : data
      } catch (reason) {
        if (!controller.signal.aborted) throw reason
        return null
      } finally {
        if (pending === controller) pending = undefined
      }
    },
  }
}

export const weatherTimeParams = selection => selection.cycle && Number.isFinite(selection.forecastHour)
  ? { cycle:selection.cycle, forecast_minutes:selection.forecastMinutes ?? Math.round(selection.forecastHour*60) }
  : { valid_time:selection.validTime }
