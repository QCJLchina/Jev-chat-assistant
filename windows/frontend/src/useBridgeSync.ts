/**
 * Progress and selection synchronisation with the backend.
 *
 * This is the only place that decides whether an incoming bridge payload is
 * still relevant. Three sources feed it — the progress poller, the selection
 * poller, and an explicit full refresh — and all three share one in-flight
 * request plus one monotonic revision counter, so a slow response can never
 * overwrite a newer task.
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { locale } from './i18n'
import { defaultReplyPreferences } from './replyPreferences'
import { bridge } from './types'
import type { Progress, UiState } from './types'

const PROGRESS_INTERVAL_MS = 350
const SELECTION_INTERVAL_MS = 1500

export type SelectionSink = {
  /** Apply a selection snapshot. Returns false when it was rejected as stale. */
  apply(next: Partial<UiState>, full?: boolean): boolean
  /** Clear session-only input that a new capture target invalidates. */
  clearSessionInput(): void
  /** True while an operation is in flight, so the selection poller stands down. */
  isBusy(): boolean
  /** The page currently shown; the selection poller only runs on the home page. */
  isHomePage(): boolean
  /** The selected input entry; selection only matters for the desktop capture. */
  isDesktopInput(): boolean
  /** Adopt an authoritative update_info published by the backend. */
  onUpdateInfo(info: NonNullable<UiState['update_info']>): void
}

export function useBridgeSync(state: UiState, sink: SelectionSink) {
  // Which operation drives the poll. Analysis runs on the home page and
  // updates on the settings page, so the poller cannot be page-scoped.
  const trackingState = ref<'analysis' | 'update' | null>(null)
  const polling = ref(false)
  const selectionPolling = ref(false)
  const progressFlight = ref<Promise<void> | null>(null)
  let progressRevision = -1
  let selectionRevision: number | undefined
  let pollTimer: number | undefined
  let selectionTimer: number | undefined

  const isTracking = computed(() => trackingState.value !== null)

  function applySelection(next: Partial<UiState>, full = false): boolean {
    if (next.selection_revision !== undefined && selectionRevision !== undefined
        && next.selection_revision < selectionRevision) return false
    // A newer capture target ends the previous session, so drop local input.
    // Seed the first revision without clearing anything.
    if (next.selection_revision !== undefined) {
      if (selectionRevision !== undefined && next.selection_revision > selectionRevision) {
        sink.clearSessionInput()
      }
      selectionRevision = Math.max(selectionRevision ?? next.selection_revision, next.selection_revision)
      state.selection_revision = selectionRevision
    }
    if (full || next.selection_mode !== undefined) state.selection_mode = next.selection_mode ?? (next.chat_rect ? 'screen' : 'window')
    if (full || next.selection_binding !== undefined) state.selection_binding = next.selection_binding ?? { status: 'none' }
    if (full || 'chat_rect' in next) state.chat_rect = next.chat_rect ?? null
    return true
  }

  /** Full state snapshot from get_state; also seeds the revision watermark. */
  function applyState(next: UiState) {
    progressRevision = next.revision
    const { selection_mode, selection_binding, selection_revision, chat_rect, ...rest } = next
    applySelection({ selection_mode, selection_binding, selection_revision, chat_rect }, true)
    // Selection invalidation comes first; this snapshot may already be new.
    Object.assign(state, rest)
    state.context_stats = next.context_stats ?? null
    state.reply_preferences = { ...defaultReplyPreferences, ...next.reply_preferences }
    state.retryable_stages = next.retryable_stages ?? []
    state.task_id = next.task_id ?? null
    state.input_source = next.input_source ?? null
    state.failed_stage = next.failed_stage ?? null
    state.status_message = next.status_message
    state.error_message = next.error_message
    if (next.update_info) sink.onUpdateInfo(next.update_info)
    locale.value = next.resolved_language ?? 'zh-CN'
    if (trackingState.value && ['idle', 'error', 'updateReady'].includes(next.phase)) {
      trackingState.value = null
    }
  }

  /** Incremental progress payload; the single entry point for stale rejection. */
  function applyProgress(result: Progress, onStatus?: (status: string) => void) {
    if (result.revision < progressRevision) return
    if (result.selection_revision !== undefined && selectionRevision !== undefined
        && result.selection_revision < selectionRevision) return
    progressRevision = result.revision
    state.revision = result.revision
    const { revision, ...changes } = result
    const { selection_mode, selection_binding, selection_revision, chat_rect, ...rest } = changes
    applySelection(changes)
    Object.assign(state, rest)
    if ('status' in changes) state.status_message = changes.status_message
    if ('error' in changes) state.error_message = changes.error_message
    if (changes.update_info) sink.onUpdateInfo(changes.update_info)
    if (typeof changes.status === 'string') onStatus?.(changes.status)
    if (['idle', 'error'].includes(state.phase)) trackingState.value = null
    if (state.phase === 'updateReady') trackingState.value = null
  }

  /** One in-flight request at a time, shared by forced refreshes and polls. */
  async function readProgress(force: boolean, onStatus?: (status: string) => void) {
    const api = bridge()
    if (!api) return
    while (progressFlight.value) await progressFlight.value
    if (!force && progressFlight.value) return
    polling.value = true
    progressFlight.value = (async () => {
      try {
        const wasCalibrating = state.phase === 'calibrating'
        applyProgress(await api.get_progress(force ? -1 : progressRevision), onStatus)
        if (wasCalibrating && state.phase === 'idle') await refreshSelection(true)
      } catch { /* Retry after the window reappears from capture. */ }
      finally { polling.value = false; progressFlight.value = null }
    })()
    await progressFlight.value
  }

  async function refreshSelection(full = true) {
    const api = bridge()
    if (!api) return
    const next = typeof api.get_selection_state === 'function'
      ? await api.get_selection_state() : await api.get_state()
    applySelection(next, full)
  }

  async function pollProgress() {
    if (!trackingState.value || polling.value || !bridge()) return
    await readProgress(false)
  }

  async function pollSelection() {
    const api = bridge()
    if (selectionPolling.value || !sink.isHomePage() || !sink.isDesktopInput()
        || sink.isBusy() || trackingState.value || polling.value
        || !['idle', 'error'].includes(state.phase)
        || typeof api?.get_selection_state !== 'function') return
    selectionPolling.value = true
    try {
      // Keep recoverable errors fresh; discard a poll if another operation began.
      if (!sink.isBusy() && !trackingState.value && ['idle', 'error'].includes(state.phase)) {
        applySelection(await api.get_selection_state(), true)
      }
    } catch { /* A transient descriptor failure must not erase a confirmed selection. */ }
    finally { selectionPolling.value = false }
  }

  async function loadState() {
    const api = bridge()
    if (api) applyState(await api.get_state())
  }

  /** Full progress only: never overwrite unsaved settings or model edits. */
  async function refreshAnalysisProgress() {
    await readProgress(true)
  }

  function start() {
    selectionTimer = window.setInterval(() => { void pollSelection() }, SELECTION_INTERVAL_MS)
    pollTimer = window.setInterval(() => { void pollProgress() }, PROGRESS_INTERVAL_MS)
  }

  function stop() {
    window.clearInterval(pollTimer)
    window.clearInterval(selectionTimer)
    window.clearTimeout(pollTimer)
    window.clearTimeout(selectionTimer)
  }

  onMounted(start)
  onBeforeUnmount(stop)

  return {
    applyProgress, applySelection, applyState, loadState, pollProgress, pollSelection,
    refreshSelection, refreshAnalysisProgress, readProgress,
    setTracking: (value: 'analysis' | 'update' | null) => { trackingState.value = value },
    isTracking, isPolling: polling,
  }
}