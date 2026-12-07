const phaseLabels = {
  submitting: '正在提交规划请求',
  waiting_for_previous: '正在释放上一次规划资源',
  queued: '等待规划资源',
  preparing: '正在准备预报风场',
  searching: '正在搜索可行航线',
  validating: '搜索并复核候选航线',
  found: '首条航线已通过全程复核',
  future_search: '正在比较未来起飞时刻',
  reconnecting: '正在重连原规划任务',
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
    else if (workflow?.stage === 'future_search') phase = 'future_search'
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
    if (phase === 'future_search') {
      if (workflow.requested_reason === 'origin_wind_limit') details.push('指定时刻起点风速达到上限')
      else if (workflow.requested_reason === 'arrival_labels') details.push('指定时刻已达到搜索状态数量上限，路线尚未确认')
      else if (workflow.requested_reason === 'first_solution_deadline') details.push('指定时刻首解预算已用完，路线尚未确认')
      else details.push('指定时刻的路线尚未确认')
    } else if (phase === 'searching' || phase === 'validating') {
      if (Number.isFinite(summary.forward_expanded)) details.push(`正向扩展 ${summary.forward_expanded} 个状态`)
      if (Number.isFinite(summary.backward_expanded)) details.push(`反向扩展 ${summary.backward_expanded} 个状态`)
      if (Number.isFinite(summary.validation_submissions)) details.push(`已送验 ${summary.validation_submissions} 个候选`)
    }
    if (Number.isFinite(summary.first_solution_budget_seconds) && ['queued','preparing','searching','validating'].includes(phase)) {
      const longFlight = summary.first_solution_budget_seconds > summary.base_first_solution_seconds
      details.push(`${longFlight ? '长航程' : '指定时刻'}首解预算 ${Math.ceil(summary.first_solution_budget_seconds)} 秒`)
    }
    publish({ label:phaseLabels[phase], detail:details.join(' · ') })
  }
}
