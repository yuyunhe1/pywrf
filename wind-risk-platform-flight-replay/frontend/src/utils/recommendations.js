const terminal = new Set(['completed', 'cancelled', 'failed', 'timed_out'])
export const RECOMMENDATION_COLORS = ['#ffb347', '#c084fc', '#34d399']
export const AWAITING_FUTURE_CONFIRMATION = 'awaiting_future_confirmation'
export const workflowLabel = stage => ({ preparing: '准备同批次风场', specified_search: '搜索指定起飞时刻',
  range_search:'在限定时间段内比较低风短航线',
  specified_improving: '比较已验收候选',
  specified_finishing: '首条可行路线已验收，结束搜索',
  [AWAITING_FUTURE_CONFIRMATION]: '等待确认', future_declined: '指定时刻未找到可行航线',
  future_search: '推荐未来起飞时间', baseline_windows: '评估原路径窗口', detour_search: '比较局部绕行方案',
  data_insufficient: '同批次风场数据不足',
  resource_limit: '资源受限，保留已确认方案', forecast_changed: '预报已更新，请重新推荐' }[stage])

const futureSearchWindReasons = new Set(['origin_wind_limit', 'first_solution_deadline', 'deep_search_deadline'])

export function createFutureSearchConsent({ submit, onChange, errorMessage, onDeclineFailure }) {
  let offer, answered
  const clear = () => {
    if (!offer) return
    offer = undefined
    onChange(null)
  }
  return {
    update(state, signal) {
      const workflow = state.workflow
      if (state.status !== AWAITING_FUTURE_CONFIRMATION || workflow?.stage !== AWAITING_FUTURE_CONFIRMATION) {
        clear()
        return
      }
      const confirmationId = workflow.confirmation_id
      if (!state.job_id || !confirmationId || confirmationId === offer?.confirmationId || confirmationId === answered || signal?.aborted) return
      offer = { jobId: state.job_id, confirmationId, signal, choice: null, error: '',
        departureAt: workflow.requested_departure_at,
        windLimited: futureSearchWindReasons.has(workflow.requested_reason),
        reason: workflow.requested_reason_message || '当前风场下未找到可行航线。' }
      onChange({ ...offer })
    },
    async decide(choice) {
      const pending = offer
      if (!pending || pending.choice !== null || pending.signal?.aborted) return
      pending.choice = choice
      pending.error = ''
      onChange({ ...pending })
      try {
        await submit(pending.jobId, pending.confirmationId, choice, pending.signal)
      } catch (reason) {
        if (offer !== pending || pending.signal?.aborted) return
        if (!choice && onDeclineFailure) {
          answered = pending.confirmationId
          clear()
          onDeclineFailure()
          return
        }
        pending.choice = null
        pending.error = errorMessage(reason)
        onChange({ ...pending })
        return
      }
      if (offer !== pending || pending.signal?.aborted) return
      answered = pending.confirmationId
      clear()
    },
    reset() { answered = undefined; clear() },
  }
}

const abortError = () => Object.assign(new Error('推荐已取消'), { name: 'AbortError' })
const pause = (ms, signal) => new Promise((resolve, reject) => {
  const stop = () => { clearTimeout(timer); reject(abortError()) }
  const timer = setTimeout(() => { signal?.removeEventListener('abort', stop); resolve() }, ms)
  signal?.addEventListener('abort', stop, { once: true })
  if (signal?.aborted) stop()
})

export function createRangeComparison({ now = () => performance.now(), wait = pause } = {}) {
  let until
  return {
    observe(state) {
      if (state.feasible && !state.result_expired && !state.server_reconnecting) {
        const remaining = state.comparison_remaining_seconds
        // A later, faster poll can correct transit delay but never extend a
        // comparison. In particular a confirmed terminal route needs no hold.
        if (Number.isFinite(remaining)) {
          until = Math.min(until ?? Infinity, now() + Math.min(10, Math.max(0, remaining)) * 1000)
        } else until ??= now() + 10000
      }
      return until
    },
    async settle(signal) {
      const remaining = until - now()
      if (remaining > 0) await wait(remaining, signal)
    },
  }
}

// The 60 s lease still releases abandoned searches. Only the submitting tab,
// on return, may restart its unconfirmed range with the original settings.
export async function pollDepartureRange(payload, owner, poll, onStatus, now = Date.now) {
  try {
    return await poll(payload)
  } catch (error) {
    if (error.code !== 'OWNER_TIMEOUT' || owner.signal.aborted) throw error
    if (Date.parse(payload.departure_end_at) < now()) throw new Error('起飞时间段已过，请重新选择。')
    onStatus?.({ status:'recovering', message:'连接已恢复，正在重新筛选起飞时刻' })
    const sequence = await owner.renewSequence()
    if (owner.signal.aborted) throw abortError()
    return poll({ ...payload, client_request_sequence:sequence })
  }
}

export async function pollRecommendationJob({ create, get, cancel, onCreated, signal, onStatus, onWorkflow,onCandidate,
  hasInitialResult=false,onProgress, onSearchProgress, wait = pause, now = Date.now, intervalMs = 750, quickPoll = false, initialDisplayDelayMs = 30000 }) {
  let id, release, done = false, result, workflow, routeRevision = -1, workflowRevision = -1, progressRevision = -1
  let displayed=hasInitialResult ? true : undefined, initialPublished = hasInitialResult, checkedRelease = false
  const started = now()
  const publish = () => {
    if (!result || displayed === result) return
    displayed = result
    onSearchProgress?.(null)
    onProgress?.(result)
  }
  try {
    if (signal?.aborted) throw abortError()
    let state = await create(signal)
    id = state.job_id
    release = onCreated?.(id)
    const deadline = started + ((state.timeout_seconds || 7200) + 120) * 1000
    for (;;) {
      if (signal?.aborted) throw abortError()
      const forecastChanged = (state.workflow && state.workflow_revision > workflowRevision ? state.workflow : workflow)?.stage === 'forecast_changed'
      if (state.result_expired || forecastChanged) { result=undefined; displayed=undefined }
      if (state.revision > routeRevision) {
        routeRevision = state.revision
        if (!forecastChanged && !state.result_expired && state.result?.analysis?.navigation_allowed && state.result.points?.length >= 2) {
          result = state.result
          onCandidate?.(result,state)
        }
      }
      if (state.workflow && state.workflow_revision > workflowRevision) {
        workflowRevision = state.workflow_revision
        workflow = state.workflow
        onWorkflow?.(workflow)
      }
      onStatus?.({ ...state, workflow })
      if (!displayed && state.progress_revision > progressRevision) {
        progressRevision = state.progress_revision
        onSearchProgress?.(terminal.has(state.status) ? null : state.search_progress)
      }
      if (terminal.has(state.status)) {
        done = true
        if (state.status === 'cancelled' && state.cancel_reason === 'owner_timeout' && !forecastChanged) {
          throw Object.assign(new Error('页面连接中断，规划已停止，请重新规划。'), {
            code: result || state.first_feasible_elapsed_seconds != null ? 'SEARCH_INTERRUPTED' : 'OWNER_TIMEOUT',
          })
        }
        if (state.status === 'cancelled') throw abortError()
        publish()
        if (state.status === 'failed' && !result && !workflow?.recommendations?.length) throw new Error(state.message)
        return { result, workflow, status: state.status, message: workflow?.message || state.message }
      }
      if (!initialPublished && result && now() - started >= initialDisplayDelayMs) { initialPublished = true; publish() }
      if (now() >= deadline) throw new Error('推荐等待达到时限，已确认方案保留')
      // Short and hot-cache jobs often finish before the standard first poll.
      // After two quick probes resume the normal cadence even on slow links.
      const elapsed = now() - started
      const delay = quickPoll && !result && state.status !== AWAITING_FUTURE_CONFIRMATION
        ? (elapsed < 200 ? 180 : elapsed < 650 ? 350 : intervalMs) : intervalMs
      // The server owns the cutoff. Schedule the next poll on its boundary
      // instead of waiting a full extra polling interval for the frozen route.
      const remaining = state.comparison_remaining_seconds
      const comparing = result && Number.isFinite(remaining) && !state.server_reconnecting
      let next = delay
      const search = state.first_search_summary
      if (!result && !state.server_reconnecting && state.status === 'running' && workflow?.stage === 'specified_search') {
        const left = search?.status === 'deep_search' ? search.deep_search_remaining_seconds
          : search?.estimated_budget_seconds - search?.search_elapsed_seconds
        if (left > 0) next = Math.min(next, Math.ceil(left * 1000) + 40)
      }
      if (comparing && remaining > 0) next = Math.min(2000, remaining * 1000 + 80)
      else if (comparing && !checkedRelease) { checkedRelease = true; next = 150 }
      await wait(result && !initialPublished ? Math.min(intervalMs, Math.max(1, initialDisplayDelayMs - elapsed)) : next, signal)
      try { state = await get(id, routeRevision, progressRevision, workflowRevision, signal) }
      catch (reason) {
        if (signal?.aborted) throw abortError()
        if (reason.response?.status && reason.response.status < 500 && reason.response.status !== 429) throw reason
        state = { ...state, result: null, workflow: null, server_reconnecting: true }
      }
    }
  } finally {
    release?.()
    onSearchProgress?.(null)
    if (id && !done) await Promise.resolve(cancel(id)).catch(() => {})
  }
}
