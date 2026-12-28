const deepSearchLabel = '风速太大，正在深度搜索'

const phaseLabels = {
  submitting: '正在提交规划请求',
  waiting_for_previous: '正在释放上一次规划资源',
  queued: '等待规划资源',
  preparing: '正在准备预报风场',
  searching: '正在搜索可行航线',
  validating: '搜索并复核候选航线',
  deep_search: deepSearchLabel,
  found: '正在比较可行航线',
  future_search: '正在比较未来起飞时刻',
  reconnecting: '正在重连原规划任务',
}

// The 3 s visibility threshold applies before adding transport/render time.
// Specified-time jobs with a server budget use its clock after queueing.
export function firstSearchBudget(state, comparisonEnds, sinceSubmit, now = performance.now()) {
  const summary = state?.first_search_summary
  const estimate = summary?.estimated_search_seconds
  if (!Number.isFinite(estimate) || !['running', 'completed', 'timed_out'].includes(state.status)) return null
  const comparing = Number.isFinite(comparisonEnds)
  if (!comparing && (state.status !== 'running' || state.feasible || !['preparing', 'searching', 'deep_search'].includes(summary.status)
    || state.workflow?.stage && !['preparing', 'specified_search', 'range_search'].includes(state.workflow.stage))) return null
  const queue = (state.queue_wait_seconds ?? 0) + (summary.queue_wait_seconds ?? 0)
  if (summary.mode === 'departure_range') {
    // The node reports elapsed work from job creation. Network and snapshot
    // preparation have already elapsed, so don't count them again on each poll.
    const used = Math.max(0, (state.elapsed_seconds ?? sinceSubmit ?? 0) - queue)
    const first = Math.max(0, (state.first_feasible_elapsed_seconds ?? used + queue) - queue)
    if (estimate < 3 && first < 3) return null
    const phase = summary.range_phase
    const probe = summary.probe_seconds ?? 4
    const started = Math.max(0, (summary.round_started_seconds ?? 0) - (summary.queue_wait_seconds ?? 0))
    // Before the first probe the warm corridor pass is normally subsecond.
    // Avoid projecting the old full-route budget onto an inexpensive check.
    // A complete lateral sweep has a 0.8 s budget. Allow one short poll for
    // validation; charge longer graph probes only when they actually start.
    const expected = comparing ? first : phase === 'probe' ? Math.max(estimate, started + probe)
      : phase === 'corridors' ? (summary.screen_seconds || 0) + (summary.direct_minutes ? .4 : 1.2) : estimate
    return { range:true, phase, used, at:now, comparisonEnds, attempted:summary.compared_departure_minutes,
      delayed: Boolean(summary.anchor_delay),
      total: expected + 10, reconnecting:Boolean(state.server_reconnecting),
      frames:summary.screen_frames, frameTotal:summary.screen_total }
  }
  // A cold weather load does not yet have a wind-adjusted deadline.
  if (summary.status === 'preparing' && state.workflow?.mode === 'specified_time') return null
  const normalBudget = summary.estimated_budget_seconds
  if (Number.isFinite(normalBudget) && Number.isFinite(summary.search_elapsed_seconds)) {
    const used = Math.max(0, summary.search_elapsed_seconds)
    const deep = summary.status === 'deep_search'
    const deepDuration = summary.deep_search_seconds ?? 60
    const remaining = summary.deep_search_remaining_seconds
      ?? (summary.first_solution_budget_seconds ?? normalBudget + deepDuration) - used
    if (estimate < 3 && !deep && used < normalBudget) return null
    return { specified: true, total: normalBudget, used, at: now, comparisonEnds,
      reconnecting: Boolean(state.server_reconnecting), deep, deepDuration,
      deepRemaining: Math.min(deepDuration, Math.max(0, remaining)) }
  }
  if (estimate < 3) return null
  const elapsed = Math.max(0, (sinceSubmit ?? state.elapsed_seconds ?? 0) - queue)
  const used = comparing ? Math.min(elapsed, Math.max(0, (state.first_feasible_elapsed_seconds ?? elapsed + queue) - queue)) : elapsed
  return { total: Math.ceil(estimate + 10), used, at: now, comparisonEnds, reconnecting: Boolean(state.server_reconnecting) }
}

// One meter per mounted bar. Only this component ticks, never the map. Changes
// to the wind estimate cannot take progress backwards or restart the finish.
export function createBudgetMeter() {
  let fraction = 0, finish
  return (budget, now) => {
    const { total, comparisonEnds, reconnecting } = budget
    const comparing = Number.isFinite(comparisonEnds)
    const elapsed = budget.used + (comparing || reconnecting ? 0 : Math.max(0, now - budget.at) / 1000)
    if (budget.complete) return { fraction: 1, label: budget.range ? '方案已确定' : '航线已确定', seconds: 0 }
    if (reconnecting) return { fraction, label: '正在重连', seconds: null }
    const ratio = elapsed / total
    if (comparing) {
      finish ??= { from: fraction || Math.min(.85, .85 * ratio), at: now }
      const left = Math.max(0, comparisonEnds - now)
      // Await the terminal profile if a network round trip straddles the deadline.
      const step = 1 - Math.min(1, left / Math.max(1, comparisonEnds - finish.at))
      fraction = Math.max(fraction, finish.from + (.995 - finish.from) * step)
      const label = budget.range ? (left ? '比较起飞方案' : '正在确认方案') : (left ? '比较可行航线' : '正在确认航线')
      return { fraction, label, seconds: left ? Math.ceil(left / 1000) : null }
    }
    if (budget.range && budget.phase) {
      const {phase, frames, frameTotal} = budget
      // Reserve the ten seconds after a certificate. Once fast probes are
      // exhausted, show measured work rather than another rolling countdown.
      const extended = ['deep','reachability','grid'].includes(phase) || budget.delayed || elapsed >= total - 10
      const progress = phase === 'screen' && frameTotal ? .22 * frames / frameTotal
        : extended ? .7 * elapsed / (elapsed + 12) : Math.min(.42, ratio)
      fraction = Math.max(fraction, progress)
      const label = phase === 'screen' ? '筛选起飞时刻' : phase === 'corridors' ? '比较低风航段'
        : phase === 'reachability' ? '检查通道可达性' : phase === 'grid' ? '筛选绕行路径'
        : budget.delayed ? '查找低风通道' : phase === 'deep' ? '深入搜索' : '搜索避风路线'
      const detail = phase === 'screen' && frameTotal ? `风场 ${frames}/${frameTotal}`
        : phase === 'deep' && budget.attempted ? `已尝试 ${budget.attempted} 个时刻`
        : extended ? `已用 ${Math.floor(elapsed)} 秒` : null
      return { fraction, label, detail, seconds: detail ? null : Math.ceil(total - elapsed) }
    }
    if (budget.specified) {
      // Interpolate only the clock provided by the server. No route change or
      // confirmation action is inferred from this local animation.
      if (budget.deep || elapsed >= total) {
        const left = Math.max(0, budget.deep ? budget.deepRemaining - (elapsed - budget.used)
          : budget.deepDuration - (elapsed - total))
        const remaining = budget.deepDuration > 0 ? left / budget.deepDuration : 0
        fraction = Math.max(fraction, .85 + .13 * (1 - remaining))
        return { fraction, label: deepSearchLabel, seconds: Math.ceil(left), deep: true }
      }
      fraction = Math.max(fraction, .85 * Math.min(1, ratio))
      return { fraction, label: '搜索航线', seconds: Math.max(0, Math.ceil(total - elapsed)) }
    }
    const progress = ratio <= 1 ? .85 * ratio : .85 + .09 * (1 - 1 / ratio)
    fraction = Math.max(fraction, progress)
    return { fraction, label: ratio < 1 ? (budget.range ? '搜索起飞方案' : '搜索航线') : '继续搜索', seconds: ratio < 1 ? Math.ceil(total - elapsed) : null }
  }
}

// Keep only scalar progress. Phase transitions are immediate; counters in the
// same phase update at most once every two seconds, independently of map layers.
export function createSearchFeedback(publish, now = Date.now) {
  let lastPhase, nextUpdate = 0
  return state => {
    const summary = state.first_search_summary || {}
    const workflow = state.workflow
    let phase = state.status
    if (state.server_reconnecting) phase = 'reconnecting'
    else if (workflow?.stage === 'future_search' && state.status !== 'queued') phase = 'future_search'
    else if (state.status === 'running') {
      phase = state.feasible ? 'found' : summary.status || 'searching'
      if (phase === 'searching' && summary.validation_submissions > 0) phase = 'validating'
    }
    if (!phaseLabels[phase]) return
    const at = now()
    if (lastPhase === phase && at < nextUpdate) return
    lastPhase = phase
    nextUpdate = at + 2000
    const details = []
    if (phase === 'searching' || phase === 'validating') {
      if (Number.isFinite(summary.forward_expanded)) details.push(`正向扩展 ${summary.forward_expanded} 个状态`)
      if (Number.isFinite(summary.backward_expanded)) details.push(`反向扩展 ${summary.backward_expanded} 个状态`)
      if (Number.isFinite(summary.validation_submissions)) details.push(`已送验 ${summary.validation_submissions} 个候选`)
    }
    publish({ label:phaseLabels[phase], detail:details.join(' · ') })
  }
}
