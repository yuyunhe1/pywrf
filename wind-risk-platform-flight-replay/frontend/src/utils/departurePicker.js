import { fromBeijingInput, toBeijingInput } from './flightReplay.js'

const minute = 60000
const utcStamp = text => Date.parse(text?.replace(/^(\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC$/, '$1T$2:00Z'))

export function availableDepartureMinutes(options, selection, now = Date.now()) {
  if (!selection.cycle || options.source?.toLowerCase().split(' ')[0] !== selection.source) return []
  const cycle = utcStamp(selection.cycle)
  const hours = options.forecast_hours_by_cycle?.[selection.cycle]
  const frames = hours?.length
    ? hours.map(hour => cycle + Math.round(hour * 60) * minute)
    : (options.valid_times || []).filter(row => row.cycle === selection.cycle).map(row => utcStamp(row.valid_time))
  const sorted = [...new Set(frames.filter(Number.isFinite))].sort((a,b) => a-b)
  const first = Math.ceil(now / minute) * minute
  const midnight = Date.parse(fromBeijingInput(toBeijingInput(new Date(now)).slice(0,10) + 'T00:00'))
  const last = Math.min(midnight + 3 * 86400000 - minute, sorted.at(-1))
  const wrf = selection.source === 'wrf'
  const output = []
  for (let i = 0; i < sorted.length; i++) {
    const at = sorted[i], next = sorted[i+1]
    // Native WRF holds one frame for ten minutes. GFS needs two adjacent hours
    // for interpolation between file times. Neither source extends past its last frame.
    const interval = wrf ? 10 : 60
    const end = wrf || next === at + interval * minute ? at + (interval-1)*minute : at
    for (let t = Math.max(first, at); t <= Math.min(end, next === undefined ? last : next-minute, last); t += minute) {
      output.push(toBeijingInput(new Date(t)))
    }
  }
  return output
}

export function fitDeparture(value, available) {
  return available.find(time => time >= (value || '')) ?? available.at(-1) ?? ''
}

export function changeDeparturePart(value, part, choice, available) {
  const date = part === 'date' ? choice : value.slice(0,10)
  const hour = part === 'hour' ? choice : value.slice(11,13)
  const target = date + 'T' + hour + ':' + (part === 'minute' ? choice : value.slice(14))
  const prefix = part === 'date' ? date : date + 'T' + hour
  return fitDeparture(target, available.filter(time => time.startsWith(prefix)))
}
