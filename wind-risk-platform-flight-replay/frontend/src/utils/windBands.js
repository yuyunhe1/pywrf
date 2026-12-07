export const WIND_BAND_COLORS = ['#00b84b', '#e6a100', '#e66b00', '#c21e1f', '#6a1b9a']
export const WIND_BAND_LABELS = ['一级风', '二级风', '三级风', '四级风', '大于四级']

export const windBandIndex = (speed, thresholds) => {
  if (speed <= thresholds.safe) return 0
  if (speed <= thresholds.notice) return 1
  if (speed <= thresholds.warning) return 2
  if (speed <= thresholds.danger) return 3
  return 4
}
