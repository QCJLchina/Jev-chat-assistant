/**
 * In-app update flow: check, download with progress, cancel, and apply.
 *
 * Progress arrives through the shared bridge poll rather than as a return
 * value, so the download percentage is read from the polled status text.
 */
import { computed, ref, watch } from 'vue'
import { checked, display, errorMessage, m } from './i18n'
import type { Message } from './i18n'
import { bridge } from './types'
import type { UiState, UpdateInfo } from './types'

export function useUpdateFlow(state: UiState, isLocked: () => boolean = () => false) {
  const updateInfo = ref<UpdateInfo | null>(null)
  const updateChecking = ref(false)
  const updateBusy = ref(false)
  const updateProgress = ref(-1)

  const updatePhase = computed(() => state.phase)
  const updateReady = computed(() => updatePhase.value === 'updateReady')
  const updateRunning = computed(() => updatePhase.value === 'updating')
  const updatePercent = computed(() => (
    updateRunning.value && updateProgress.value >= 0 ? updateProgress.value : null))
  const updateStatusText = computed(() => display(state.status_message ?? state.status))

  async function checkForUpdates(manual = true) {
    const api = bridge()
    if (!api || isLocked() || updateChecking.value || updateBusy.value) return
    updateChecking.value = true
    try {
      updateInfo.value = checked(await api.check_for_updates())
      if (manual) {
        notify(m(updateInfo.value.update_available ? 'update.available' : 'update.latest',
          { version: updateInfo.value.latest_version }))
      }
    } catch (error) {
      if (manual) notify(errorMessage(error), true)
    } finally { updateChecking.value = false }
  }

  async function startUpdateDownload() {
    const api = bridge()
    if (!api || isLocked() || updateChecking.value || updateBusy.value
        || updateInfo.value?.installable !== true) return
    updateBusy.value = true
    updateProgress.value = 0
    tracking.value = 'update'
    try {
      checked(await api.download_update())
    } catch (error) {
      tracking.value = null
      notify(errorMessage(error), true)
    } finally { updateBusy.value = false }
  }

  async function cancelUpdateDownload() {
    // The backend settles the phase; a failure here is not actionable.
    try { await bridge()?.cancel_update() } catch { /* state will settle */ }
  }

  async function applyUpdateNow() {
    const api = bridge()
    if (!api || !updateReady.value || updateBusy.value || updateChecking.value) return
    updateBusy.value = true
    try {
      checked(await api.apply_update())
    } catch (error) {
      notify(errorMessage(error), true)
    } finally { updateBusy.value = false }
  }

  // Injected so this module does not depend on the sync composable.
  let tracking: { value: 'analysis' | 'update' | null } = { value: null }
  function bindTracking(store: { value: 'analysis' | 'update' | null }) { tracking = store }

  let notify: (message: Message | string, isError?: boolean) => void = () => {}
  function bindNotifier(fn: (message: Message | string, isError?: boolean) => void) { notify = fn }

  /** Pull a percentage out of the polled status text, e.g. "下载中 42%". */
  function readProgress(status: string) {
    const match = /(\d{1,3})%/.exec(status)
    if (match) updateProgress.value = Number(match[1])
    else if (state.phase !== 'updating') updateProgress.value = -1
    if (state.phase === 'idle' || state.phase === 'error') updateProgress.value = -1
    if (state.phase === 'updateReady') updateProgress.value = 100
  }

  // Observe the authoritative state directly: both full snapshots and progress
  // polls update it, so progress cannot be lost through an unwired callback.
  watch(() => [state.phase, state.status] as const, () => readProgress(state.status), { immediate: true })

  function onUpdateInfo(info: UpdateInfo) { updateInfo.value = info }

  return {
    updateInfo, updateChecking, updateBusy, updateProgress, updateReady,
    updateRunning, updatePercent, updateStatusText, checkForUpdates,
    startUpdateDownload, cancelUpdateDownload, applyUpdateNow,
    readProgress, onUpdateInfo, bindTracking, bindNotifier,
  }
}