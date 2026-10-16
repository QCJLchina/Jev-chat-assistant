/**
 * Capture target selection: fixed screen region or a window that follows a
 * confirmed binding. Calibration runs an overlay on the backend, so this module
 * only drives which entry is active and how the candidate list is refreshed.
 */
import { computed, ref } from 'vue'
import { checked, errorMessage, m, t } from './i18n'
import type { Message } from './i18n'
import { bridge } from './types'
import type { BindingCandidate, SelectionMode, UiState } from './types'

export function useSelectionBinding(
  state: UiState,
  notify: (message: Message | string, isError?: boolean) => void,
  setBusy: (reason: 'binding' | 'calibration', active: boolean) => void,
  isLocked: () => boolean,
) {
  const bindingCandidates = ref<BindingCandidate[]>([])
  const selectedBindingId = ref('')
  const showBinding = ref(false)

  const selectionMode = computed<SelectionMode>(() => state.selection_mode
    ?? (state.chat_rect ? 'screen' : 'window'))
  const bindingStatus = computed(() => state.selection_binding?.status ?? 'none')
  const fixedRectValid = computed(() => !!state.chat_rect)
  const desktopReady = computed(() => selectionMode.value === 'window'
    ? bindingStatus.value === 'bound' : fixedRectValid.value)
  const bindingStatusText = computed(() => selectionMode.value === 'screen'
    ? t(fixedRectValid.value ? 'capture.ready' : 'binding.fixedRequired')
    : bindingStatus.value === 'bound'
      ? t('binding.bound', { name: state.selection_binding?.display_name ?? '' })
      : t(`binding.${bindingStatus.value === 'needs_confirmation' ? 'needsConfirmation' : bindingStatus.value}`))
  const supportsBinding = () => typeof bridge()?.set_selection_mode === 'function'
  // Tracks this dialog's own in-flight request, mirroring the button states.
  const ownBusy = ref(false)

  async function refreshBindingCandidates() {
    const api = bridge()
    // Only this dialog's own busy flag guards it, so the refresh button stays
    // usable while the dialog is open.
    if (typeof api?.get_binding_candidates !== 'function' || ownBusy.value) return
    setBusy('binding', true)
    ownBusy.value = true
    selectedBindingId.value = ''
    bindingCandidates.value = []
    try {
      bindingCandidates.value = checked(await api.get_binding_candidates()).candidates
    } catch (error) { notify(errorMessage(error), true) }
    finally { ownBusy.value = false; setBusy('binding', false) }
  }

  async function chooseBinding() {
    if (isLocked() || typeof bridge()?.get_binding_candidates !== 'function') return
    showBinding.value = true
    await refreshBindingCandidates()
  }

  async function confirmBinding(refresh: () => Promise<void>) {
    const api = bridge()
    if (ownBusy.value || typeof api?.confirm_binding !== 'function'
        || !bindingCandidates.value.some(item => item.id === selectedBindingId.value)) return
    ownBusy.value = true
    setBusy('binding', true)
    try {
      checked(await api.confirm_binding(selectedBindingId.value))
      await refresh()
      showBinding.value = false
    } catch (error) { notify(errorMessage(error), true) }
    finally { ownBusy.value = false; setBusy('binding', false) }
  }

  async function changeSelectionMode(mode: SelectionMode, refresh: () => Promise<void>) {
    const api = bridge()
    if (isLocked() || typeof api?.set_selection_mode !== 'function') return false
    setBusy('binding', true)
    try {
      checked(await api.set_selection_mode(mode))
      await refresh()
      return true
    } catch (error) { notify(errorMessage(error), true); return false }
    finally { setBusy('binding', false) }
  }

  async function calibrate(refresh: () => Promise<void>, onTracking: (value: 'analysis' | 'update' | null) => void) {
    const api = bridge()
    if (!api || isLocked()) return false
    setBusy('calibration', true)
    const previousPhase = state.phase
    state.phase = 'calibrating'
    try {
      checked(await api.start_calibration(selectionMode.value))
      onTracking('analysis')
      notify(m('capture.drag'))
      await refresh()
      if (state.phase === 'idle') await refresh()
      return true
    } catch (error) {
      state.phase = previousPhase
      notify(errorMessage(error), true)
      return false
    } finally { setBusy('calibration', false) }
  }

  return {
    bindingCandidates, selectedBindingId, showBinding, selectionMode, bindingStatus,
    fixedRectValid, desktopReady, bindingStatusText, supportsBinding,
    refreshBindingCandidates, chooseBinding, confirmBinding, changeSelectionMode, calibrate,
  }
}