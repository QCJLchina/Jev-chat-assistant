/**
 * Model configuration editing: the draft profile, provider presets, model list
 * fetching, and connection testing. Staged edits live in `state.profiles` and
 * are only persisted by the settings save.
 */
import { computed, reactive, ref, watch } from 'vue'
import type { Ref } from 'vue'
import { checked, errorMessage, m } from './i18n'
import type { Message } from './i18n'
import { bridge } from './types'
import type { Profile, UiState } from './types'

const ADDRESS_DEBOUNCE_MS = 700
const endpointSuffixes: Record<string, string> = {
  'openai-chat': '/chat/completions', 'openai-responses': '/responses', anthropic: '/messages',
}

export function normalizeEndpointUrl(url: string, protocol: string) {
  const suffix = endpointSuffixes[protocol]
  if (!suffix) return url
  let value = url.trim().replace(/\/+$/, '')
  for (const known of Object.values(endpointSuffixes)) {
    if (value.toLowerCase().endsWith(known)) { value = value.slice(0, -known.length); break }
  }
  if (/\/v\d+$/i.test(value)) value += suffix
  return value
}

export function presetUrl(url: string) {
  return url.trim().replace(/\/+$/, '').replace(/\/(chat\/completions|responses|messages|models)$/, '')
}

export function localUrl(url: string) {
  try { return ['localhost', '127.0.0.1', '[::1]', '::1'].includes(new URL(url).hostname) }
  catch { return false }
}

export function useModelProfiles(state: UiState, dialogOpen: Ref<boolean>, notify: (message: Message | string, isError?: boolean) => void) {
  const editingId = ref('')
  const draft = reactive<Profile>({
    id: '', name: '', base_url: '', model: '', max_tokens: 400,
    key_configured: false, api_key: '', protocol: 'openai-chat',
  })
  const draftPreset = ref('custom')
  const draftKeyVisible = ref(false)
  const modelOptions = ref<string[]>([])
  const modelStatus = ref<Message | string>(m('model.listHint'))
  const modelBusy = ref(false)
  const testing = ref(false)
  const showModelList = ref(false)
  const modelListIndex = ref(-1)
  const modelNameInput = ref<HTMLInputElement | null>(null)
  const selectedPreset = computed(() => state.provider_presets?.find(p => p.id === draftPreset.value))

  // One token discards list responses that arrive after the user changed the
  // provider, protocol, address or key they were requested for.
  let requestNo = 0
  let addressTimer: number | undefined
  let keyTimer: number | undefined

  function matchPreset() {
    return state.provider_presets?.find(p => p.protocol === draft.protocol
      && presetUrl(p.base_url) === presetUrl(draft.base_url))
  }
  function closeModelList() { showModelList.value = false; modelListIndex.value = -1 }
  function filteredModelOptions() {
    const query = draft.model.trim().toLowerCase()
    if (!query) return modelOptions.value
    return modelOptions.value.filter(model => model.toLowerCase().includes(query))
  }
  function chooseModel(model: string) {
    draft.model = model
    closeModelList()
    modelNameInput.value?.focus()
  }
  function onModelNameKeydown(event: KeyboardEvent) {
    const options = filteredModelOptions()
    if (!showModelList.value || !options.length) return
    if (event.key === 'ArrowDown') { event.preventDefault(); modelListIndex.value = (modelListIndex.value + 1) % options.length }
    else if (event.key === 'ArrowUp') { event.preventDefault(); modelListIndex.value = modelListIndex.value <= 0 ? options.length - 1 : modelListIndex.value - 1 }
    else if (event.key === 'Enter' && modelListIndex.value >= 0) { event.preventDefault(); chooseModel(options[modelListIndex.value]) }
    else if (event.key === 'Escape') { event.preventDefault(); closeModelList() }
  }
  function resetDraft() {
    Object.assign(draft, { id: '', name: '', base_url: '', model: '', max_tokens: 400, key_configured: false, api_key: '', protocol: 'openai-chat' })
    draftKeyVisible.value = false
    closeModelList()
    modelOptions.value = []
    modelStatus.value = m('model.listHint')
  }
  function canFetchModels() { return /^https?:\/\//i.test(draft.base_url.trim()) }
  function canAutoFetch() {
    return canFetchModels()
      && (!!draft.api_key?.trim() || !!(editingId.value && draft.key_configured) || localUrl(draft.base_url))
  }
  function chooseProvider(value: string) {
    requestNo++
    window.clearTimeout(addressTimer)
    window.clearTimeout(keyTimer)
    modelBusy.value = false
    closeModelList()
    draftPreset.value = value
    const preset = selectedPreset.value
    if (!preset) return
    draft.api_key = ''
    draft.key_configured = false
    Object.assign(draft, { protocol: preset.protocol, name: preset.name, base_url: preset.base_url, model: preset.default_model })
    modelOptions.value = [...preset.models]
    modelStatus.value = m('model.presetModels')
  }

  async function refreshModels() {
    if (!canFetchModels()) { modelStatus.value = m('model.listHint'); return }
    const api = bridge()
    if (!api) return
    const url = draft.base_url.trim()
    const token = ++requestNo
    modelBusy.value = true
    modelStatus.value = m('model.loading')
    try {
      const result = checked(await api.fetch_models(JSON.stringify({
        profile_id: editingId.value, base_url: url,
        api_key: draft.api_key?.trim() || '', protocol: draft.protocol,
      })))
      if (token !== requestNo || url !== draft.base_url.trim()) return
      modelOptions.value = result.models
      modelStatus.value = m('model.found', { count: result.models.length })
    } catch (error) {
      if (token !== requestNo || url !== draft.base_url.trim()) return
      // A failed list must never leave the user stuck: keep the preset models.
      modelOptions.value = [...(selectedPreset.value?.models || [])]
      modelStatus.value = m('model.manual', { detail: errorMessage(error) })
    } finally {
      if (token === requestNo) modelBusy.value = false
    }
  }

  function scheduleRefresh() {
    window.clearTimeout(addressTimer)
    if (dialogOpen.value && canAutoFetch()) {
      addressTimer = window.setTimeout(() => { void refreshModels() }, ADDRESS_DEBOUNCE_MS)
    }
  }

  watch(() => draft.base_url, (value, old) => {
    const normalized = normalizeEndpointUrl(value, draft.protocol)
    if (normalized !== value.trim()) { draft.base_url = normalized; return }
    if (old && presetUrl(value) !== presetUrl(old)) {
      // A different provider invalidates the typed key and the preset list.
      draftPreset.value = matchPreset()?.id || 'custom'
      draft.api_key = ''
      modelOptions.value = [...(selectedPreset.value?.models || [])]
      closeModelList()
      modelStatus.value = selectedPreset.value ? m('model.presetModels') : m('model.urlChanged')
      requestNo++
      modelBusy.value = false
    }
    scheduleRefresh()
  })
  watch(() => draft.api_key, value => {
    window.clearTimeout(keyTimer)
    if (value?.trim() && /^https?:\/\//i.test(draft.base_url.trim())) {
      keyTimer = window.setTimeout(() => { void refreshModels() }, ADDRESS_DEBOUNCE_MS)
    }
  })
  watch(() => draft.protocol, () => {
    requestNo++
    modelOptions.value = [...(selectedPreset.value?.models || [])]
    closeModelList()
    const normalized = normalizeEndpointUrl(draft.base_url, draft.protocol)
    if (normalized !== draft.base_url.trim()) draft.base_url = normalized
    scheduleRefresh()
  })

  async function testConnection() {
    const api = bridge()
    if (!api) return
    if (!draft.model.trim()) { notify(m('model.nameRequired'), true); return }
    testing.value = true
    try {
      const result = checked(await api.test_model(JSON.stringify({
        profile_id: editingId.value, base_url: draft.base_url.trim(), model: draft.model.trim(),
        api_key: draft.api_key?.trim() || '', protocol: draft.protocol,
      })))
      notify(m('model.connected', { detail: result.message_message ?? result.message ?? m('model.responded') }))
    } catch (error) {
      notify(errorMessage(error), true)
    } finally { testing.value = false }
  }

  function dispose() {
    window.clearTimeout(addressTimer)
    window.clearTimeout(keyTimer)
  }

  return {
    editingId, draft, draftPreset, draftKeyVisible, modelOptions, modelStatus,
    modelBusy, testing, showModelList, modelListIndex, modelNameInput,
    selectedPreset, closeModelList, filteredModelOptions, chooseModel,
    onModelNameKeydown, resetDraft, chooseProvider, refreshModels,
    testConnection, matchPreset, canAutoFetch, canFetchModels, dispose,
  }
}