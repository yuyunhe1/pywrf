// Use the observation valid at departure; never bridge a missing WRF interval.
export function departureFrame(selected, rows, departure) {
  const step = selected.source === 'wrf' ? 10 : 60
  const at = Math.floor(departure / (step * 60000)) * step * 60000
  const utc = new Date(at).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'
  const row = rows.find(item => item.valid_time === utc && item.cycle === selected.cycle)
  if (row) return row
  // GFS catalogues omit the current hour once it has started. Request that
  // exact file from the same cycle; a missing file is an error, not a fallback.
  const cycle = Date.parse(selected.cycle.replace(' UTC', ':00Z').replace(' ', 'T'))
  const hour = (at - cycle) / 3600000
  if (selected.source !== 'gfs' || !Number.isInteger(hour) || hour < 0 || at >= Date.now() + 3600000) {
    throw Error('起飞时刻没有对应的风场数据，请调整起飞时间。')
  }
  const label = new Date(at + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ') + ' 北京时间'
  return { cycle: selected.cycle, forecast_hour: hour, valid_time: utc, label }
}

// Use the map's exact catalogue entry, including its cycle and native minute.
export function selectedDepartureFrame(selected, rows) {
  const frame = rows.find(row => row.label === selected.validTime && row.cycle === selected.cycle
    && (row.forecast_minutes ?? Math.round(row.forecast_hour * 60)) === selected.forecastMinutes)
  if (!frame) throw Error('所选预报已更新，请重新选择风场时刻。')
  return frame
}
