<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { checked, display, errorMessage, languages, locale, m, t } from './i18n'
import type { Language, Message } from './i18n'
import { version as appVersion } from '../package.json'
import PersonalPanel from './PersonalPanel.vue'
import { blankContact } from './types'
import type { Contact, Personal } from './types'
import ContextOptions from './ContextOptions.vue'
import MessageReview from './MessageReview.vue'
import type { ReviewMessage } from './MessageReview.vue'
import { fallbackReplyIntents, fallbackRewriteActions, draftWithinCapacity } from './review'
import type { ReplyIntent } from './review'
import { fallbackLimits, defaultContext, unicodeLength } from './contextOptions'
import type { AnalysisContext, ContextStats, SelectionMode } from './contextOptions'
import ReplyPreferencesFields from './ReplyPreferences.vue'
import { defaultReplyPreferences } from './replyPreferences'
import type { ReplyPreferences } from './replyPreferences'
import { bridge, defaultModules, optionalModules } from './types'
import type { AnalysisResult, OptionalModule, Profile, RetryStage, UiState } from './types'
import { useBridgeSync } from './useBridgeSync'
import { useBusyLock } from './useBusyLock'
import { useModelProfiles, localUrl } from './useModelProfiles'
import { useSelectionBinding } from './useSelectionBinding'
import { useUpdateFlow } from './useUpdateFlow'
import {
  ArrowLeft, ArrowRight, Bot, Check, CheckCircle2, ChevronDown, ChevronRight,
  CircleHelp, Copy, Cpu, Download, Eye, EyeOff, KeyRound, LoaderCircle,
  LockKeyhole, MessageCircle, Plus, RefreshCw, RotateCw, Save,
  Settings2, ShieldCheck, Sparkles, Trash2, X,
} from '@lucide/vue'

const initial: UiState = {
  language: 'system', resolved_language: 'zh-CN', status_message: m('status.initial'),
  revision: 0, status: '', phase: 'idle', preview: [], analysis: null,
  suggestions: [], error: '', version: appVersion, chat_rect: null, jev_key_configured: false,
  relationship: '对方是我的朋友；from=me 是我发的，from=other 是对方发的', allowed_titles: [],
  profiles: [], active_model_id: '',
  reply_preferences: { ...defaultReplyPreferences }, task_id: null, input_source: null,
  failed_stage: null, retryable_stages: [],
}
const state = reactive<UiState>({ ...initial })

const page = ref<'home' | 'settings'>('home')
const showModel = ref(false)
const pendingDelete = ref<Profile | null>(null)
const inputSource = ref<'desktop' | 'text'>('desktop')
const replyIntent = ref<ReplyIntent>('general')
const reviewMessages = ref<ReviewMessage[]>([])
const reviewOriginal = ref<ReviewMessage[]>([])
const reviewPreviewImage = ref('')
const showReviewOcrExtras = computed(() => state.input_source === 'desktop' || inputSource.value === 'desktop')
const sessionConfirm = ref(false)
const textInput = ref('')
const context = ref<AnalysisContext>({ ...defaultContext })
const contact = ref(blankContact())
const mask = ref(false)
const terms = ref('')
const imitate = ref(false)
const summarize = ref(false)
const sessionEpoch = ref(0)
function clearPerson() {
  sessionEpoch.value++
  contact.value = blankContact()
  terms.value = ''
  imitate.value = false
}
const personal = computed<Personal | undefined>(() => {
  const { relationship, notes, tone } = contact.value
  if (!relationship && !notes && !tone && !mask.value && !imitate.value && !summarize.value) return undefined
  return { relationship, notes, tone, mask: mask.value, terms: mask.value ? terms.value : '',
    imitate: imitate.value, summarize: summarize.value }
})
function reviewContext() {
  return personal.value ? { ...context.value, personal: personal.value } : { ...context.value }
}
const topmost = ref(true)
const streaming = ref(false)
const quickBusy = ref(false)
const pageNotice = ref('')
async function toggleQuick(kind: 'compact' | 'shortcut') {
  const api = bridge()
  if (!api || quickBusy.value) return
  quickBusy.value = true
  try {
    if (kind === 'compact') state.compact = checked(await api.set_compact(!state.compact)).compact
    else state.shortcut_active = checked(await api.set_shortcut(!state.shortcut_active)).active
  } catch (error) { notify(errorMessage(error), true) }
  finally { quickBusy.value = false }
}
async function shortcutCaptureFromMini() {
  await toggleQuick('compact')
  if (!state.compact && !state.review_id) await analyze()
}
async function shortcutCapture() {
  if (!state.shortcut_active || page.value !== 'home' || operationsLocked.value || showModel.value
      || sessionConfirm.value || showBinding.value || quickBusy.value || inputSource.value !== 'desktop') return
  if (state.compact) await toggleQuick('compact')
  if (!state.review_id && canAnalyze.value) await analyze()
  else if (state.review_id && !reviewDirty.value) await addPage()
}
async function addPage() {
  const api = bridge()
  const id = state.review_id
  if (!api || !id || operationsLocked.value || reviewDirty.value) return
  await withLock('analysis-request', async () => {
    try {
      const result = checked(await api.add_page(id))
      await sync.refreshAnalysisProgress()
      pageNotice.value = result.overlap ? t('quick.merged', { count: result.overlap }) : t('quick.check')
    } catch (error) { notify(errorMessage(error), true) }
  })
}
const toast = ref<Message | string>('')
const toastError = ref(false)
const jevKey = ref('')
const jevKeyVisible = ref(false)
const clearJevKey = ref(false)
const temporaryEnabled = ref(false)
const temporaryOpen = ref(false)
// Session-only overrides survive navigation and subsequent runs, without saving settings.
const temporaryOverrides = ref<Partial<ReplyPreferences>>({})
let toastTimer: number | undefined

function notify(message: Message | string, isError = false) {
  toast.value = message
  toastError.value = isError
  window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = '' }, 3000)
}

// --- derived state ---------------------------------------------------------

const replyIntentOptions = computed(() => state.reply_intents ?? fallbackReplyIntents)
const rewriteActionOptions = computed(() => state.rewrite_actions ?? fallbackRewriteActions)
const moduleVisibility = computed(() => ({ ...defaultModules, ...state.module_visibility }))
const analysisRunning = computed(() => ['capturing', 'recognizing', 'judging', 'generating', 'ranking', 'rewriting'].includes(state.phase))
const effectivePreferences = computed<ReplyPreferences>(() => ({ ...state.reply_preferences, ...temporaryOverrides.value }))
const reviewDirty = computed(() => JSON.stringify(reviewMessages.value) !== JSON.stringify(reviewOriginal.value))
// The bridge publishes the authoritative budgets; the local constants only
// cover a bridge-less preview and must never be treated as the real limit.
const textLimit = computed(() => state.limits?.text ?? fallbackLimits.text)
const draftCapacityOk = computed(() => draftWithinCapacity(reviewMessages.value,
  state.limits?.draft_messages ?? fallbackLimits.draft_messages,
  state.limits?.draft_characters ?? fallbackLimits.draft_characters))
const textCount = computed(() => Array.from(textInput.value).length)
const pasteLimit = computed(() => summarize.value ? state.limits?.draft_characters ?? fallbackLimits.draft_characters : textLimit.value)
const textTooLong = computed(() => textCount.value > pasteLimit.value)
const contextTooLong = computed(() => unicodeLength(context.value.prior_text) > textLimit.value
  || unicodeLength(context.value.background) > textLimit.value)
const stageLabels = computed<Record<RetryStage, string>>(() => ({
  capture: t('feature.stageCapture'), judge: t('feature.stageJudge'),
  generate: t('feature.stageGenerate'), rank: t('feature.stageRank'),
  rewrite: t('review.stageRewrite'),
}))
const timingLabels = computed<Record<string, string>>(() => ({
  capturing: t('feature.stageCapture'), recognizing: t('status.recognizing'),
  judging: t('feature.stageJudge'), generating: t('feature.stageGenerate'),
  ranking: t('feature.stageRank'), rewriting: t('review.stageRewrite'),
}))
const retryExplanation = computed(() => {
  const stage = state.failed_stage
  if (!stage) return ''
  return t(`experience.retry.${stage}`)
})

// --- busy lock -------------------------------------------------------------

const updates = useUpdateFlow(state, () => operationsLocked.value)
const { locked: operationsLocked, hold, withLock, reasons: lockReasons } = useBusyLock(() => [
  ...(showBinding.value ? ['binding-dialog'] : []),
  ...(analysisRunning.value ? ['analysis-running'] : []),
  ...(state.phase === 'calibrating' ? ['calibrating'] : []),
  ...(updates.updateRunning.value ? ['update-running'] : []),
  ...(updates.updateReady.value ? ['update-ready'] : []),
  ...(updates.updateBusy.value ? ['update-request'] : []),
  ...(updates.updateChecking.value ? ['update-check'] : []),
  ...(languageBusy.value ? ['language'] : []),
])
// Template-facing busy flags. Each one answers "is this specific operation in
// flight?", derived from the named lock reasons rather than a boolean of its own.
const analysisBusy = computed(() => lockReasons.value.has('analysis-request'))
const cancelBusy = computed(() => lockReasons.value.has('cancel'))
const calibrationBusy = computed(() => lockReasons.value.has('calibration'))
const activeModelBusy = computed(() => lockReasons.value.has('active-model'))
const bindingBusy = computed(() => lockReasons.value.has('binding'))
const busy = computed(() => lockReasons.value.has('settings'))
const sessionBusy = computed(() => lockReasons.value.has('session'))
const canResetSession = computed(() =>
  !sessionBusy.value
  && !analysisBusy.value
  && !busy.value
  && !bindingBusy.value
  && !calibrationBusy.value
  && !showBinding.value
  && state.phase !== 'calibrating'
  && !updates.updateRunning.value
  && !updates.updateReady.value
  && !updates.updateBusy.value
  && !updates.updateChecking.value
)
const languageBusy = ref(false)
const visibilityBusy = ref(false)

// --- progress synchronisation ---------------------------------------------

// Statistics come from the backend, which owns the prefix parser and the
// character budget. A stale answer is kept while the newer one is in flight,
// and any edit after the last answer blocks submission until it refreshes.
const draftStats = ref<ContextStats | null>(null)
const draftStatsSignature = ref('')
const draftStatsCurrent = computed(() => draftStatsSignature.value === draftSignature.value)
const draftStatsWithinLimit = computed(() => (draftStats.value?.characters ?? 0) <= textLimit.value)
const draftSignature = computed(() => JSON.stringify([
  reviewMessages.value.map(m => [m.side, m.text]), context.value.prior_text,
  context.value.background, context.value.message_limit, personal.value,
]))
let draftStatsTimer: number | undefined
let draftStatsToken = 0

function clearContextSupplements() {
  // Rebinding a capture window does not discard independent pasted input.
  // Switching contacts goes through resetSession and clears both.
  clearPerson()
  reviewPreviewImage.value = ''
  state.stream_preview = []
  context.value = { ...context.value, prior_text: '', background: '' }
}
function clearAnalysisState() {
  state.stage_timings = {}
  state.active_stage = null
  state.active_stage_elapsed_ms = 0
  state.review_id = null
  state.review_messages = []
  draftStatsToken++
  draftStats.value = null
  draftStatsSignature.value = ''
  state.reply_histories = []
  state.reply_revision = 0
  state.ranking_valid = false
  state.task_id = null
  state.input_source = null
  state.preview = []
  state.analysis = null
  state.suggestions = []
  state.context_stats = null
  state.failed_stage = null
  state.retryable_stages = []
  state.error = ''
  state.error_message = undefined
  state.status = ''
  state.status_message = undefined
}

const sync = useBridgeSync(state, {
  apply: (next, full) => sync.applySelection(next, full),
  clearSessionInput: () => { clearContextSupplements(); clearAnalysisState() },
  isBusy: () => operationsLocked.value,
  isHomePage: () => page.value === 'home',
  isDesktopInput: () => inputSource.value === 'desktop',
  onUpdateInfo: (info) => updates.onUpdateInfo(info),
})
updates.bindNotifier(notify)
updates.bindTracking(computed({
  get: () => sync.isTracking.value ? 'analysis' as const : 'update' as const,
  set: (value) => sync.setTracking(value),
}) as unknown as { value: 'analysis' | 'update' | null })

watch(() => state.phase, (phase) => {
  if (analysisRunning.value && !sync.isTracking.value) sync.setTracking('analysis')
  if (['idle', 'error'].includes(phase)) sync.setTracking(null)
})

async function refreshDraftStats(immediate = false) {
  window.clearTimeout(draftStatsTimer)
  const request = async () => {
    const api = bridge()
    const reviewId = state.review_id
    if (!reviewId || !api) return
    const signature = draftSignature.value
    const token = ++draftStatsToken
    try {
      const result = checked(await api.preview_review({
        review_id: reviewId, messages: reviewMessages.value.map(m => ({ ...m })),
        context: reviewContext(),
      }))
      // A newer request, a newer draft or a discarded review wins.
      if (token !== draftStatsToken || reviewId !== state.review_id || signature !== draftSignature.value) return
      draftStats.value = result.context_stats
      draftStatsSignature.value = signature
    } catch (error) {
      if (token === draftStatsToken && reviewId === state.review_id && signature === draftSignature.value) {
        draftStats.value = null
        draftStatsSignature.value = ''
        notify(errorMessage(error), true)
      }
    }
  }
  if (immediate) await request()
  else draftStatsTimer = window.setTimeout(() => { void request() }, 400)
}

watch(() => state.review_id, () => {
  pageNotice.value = ''
  // A WebView reload can restore a draft before the user chooses an input.
  if (state.review_id && state.input_source) inputSource.value = state.input_source
  draftStats.value = null
  draftStatsSignature.value = ''
  reviewPreviewImage.value = ''
  reviewOriginal.value = (state.review_messages ?? []).map(m => ({ ...m }))
  reviewMessages.value = reviewOriginal.value.map(m => ({ ...m }))
  draftStatsToken++
  void refreshDraftStats(true)
})
watch(draftSignature, () => { if (state.review_id) void refreshDraftStats() })

const canSubmitReview = computed(() => !!state.review_id && !operationsLocked.value && !contextTooLong.value
  && draftCapacityOk.value && reviewMessages.value.some(m => m.text.trim())
  && draftStatsCurrent.value && draftStatsWithinLimit.value)
const retryStages = computed(() => (['capture', 'judge', 'generate', 'rank', 'rewrite'] as RetryStage[])
  .filter(stage => state.retryable_stages.includes(stage) && (stage !== 'capture' || (state.input_source === 'desktop' && desktopReady.value))))

function requestNewSession() {
  if (!canResetSession.value) return
  if (contact.value.name || personal.value || textInput.value || context.value.prior_text || context.value.background || state.task_id || state.review_id || state.suggestions.length || state.analysis) {
    sessionConfirm.value = true
  } else {
    void resetSession()
  }
}

async function resetSession(next?: Contact | Event) {
  if (!canResetSession.value || !bridge()?.reset_session) return
  await withLock('session', async () => {
    try {
      const result = checked(await bridge()!.reset_session())
      sync.applyProgress(result)
      textInput.value = ''
      clearPerson()
      if (next && 'id' in next) contact.value = next
      context.value = { ...defaultContext }
      reviewMessages.value = []
      reviewOriginal.value = []
      temporaryOverrides.value = {}
      temporaryEnabled.value = false
      replyIntent.value = 'general'
      sessionConfirm.value = false
      reviewPreviewImage.value = ''
    } catch (error) { notify(errorMessage(error), true) }
  })
}

async function loadReviewPreview(messageId: string) {
  if (!state.review_id || !bridge()?.get_review_preview) return
  try {
    const result = checked(await bridge()!.get_review_preview(state.review_id, messageId))
    reviewPreviewImage.value = result.image ?? ''
    if (!result.image) notify(t('review.previewUnavailable'), true)
  } catch (error) { notify(errorMessage(error), true) }
}

// --- settings, language, module visibility --------------------------------

async function setModuleVisibility(changes: Partial<Record<OptionalModule, boolean>>) {
  const api = bridge()
  if (visibilityBusy.value || busy.value || !api) return
  visibilityBusy.value = true
  try {
    state.module_visibility = checked(await api.set_module_visibility(changes)).module_visibility
  } catch (error) { notify(errorMessage(error), true) }
  finally { visibilityBusy.value = false }
}
async function changeModuleVisibility(id: OptionalModule, event: Event) {
  const checkbox = event.target as HTMLInputElement
  await setModuleVisibility({ [id]: checkbox.checked })
  checkbox.checked = moduleVisibility.value[id]
}

async function changeLanguage(event: Event) {
  const select = event.target as HTMLSelectElement
  const api = bridge()
  if (languageBusy.value || busy.value) { select.value = state.language; return }
  const chosen = select.value as Language
  languageBusy.value = true
  try {
    if (!api) throw m('bridge.unavailable')
    const result = checked(await api.set_language(chosen))
    state.language = result.language
    state.resolved_language = result.resolved_language
    locale.value = result.resolved_language
    notify(m('language.saved'))
  } catch (error) { notify(errorMessage(error), true) }
  finally {
    select.value = state.language
    languageBusy.value = false
  }
}

// --- model profiles --------------------------------------------------------

const models = useModelProfiles(state, showModel, notify)
// Template bindings. Vue's compiler resolves setup-scope names statically, so
// each one has to be destructured explicitly rather than accessed as `models.x`.
const {
  editingId, draft, draftPreset, draftKeyVisible, modelOptions, modelStatus,
  modelBusy, testing, showModelList, modelListIndex, modelNameInput,
  selectedPreset, closeModelList, filteredModelOptions, chooseModel,
  onModelNameKeydown, chooseProvider, refreshModels,
  testConnection, canFetchModels,
} = models

function addModel() {
  models.editingId.value = ''
  models.resetDraft()
  models.chooseProvider(state.provider_presets?.[0]?.id || 'custom')
  showModel.value = true
}
function editModel(item: Profile) {
  models.editingId.value = item.id
  Object.assign(models.draft, { ...item, api_key: '' })
  models.draftPreset.value = models.matchPreset()?.id || 'custom'
  models.modelOptions.value = [...(models.selectedPreset.value?.models || [])]
  models.modelStatus.value = item.key_configured ? m('key.savedHint') : m('model.listHintEdit')
  showModel.value = true
}
function saveModel() {
  const draft = models.draft
  if (!draft.name.trim() || !draft.base_url.trim() || !draft.model.trim()) { notify(m('model.required'), true); return }
  const id = models.editingId.value || crypto.randomUUID()
  const next: Profile = { ...draft, id, name: draft.name.trim(), base_url: draft.base_url.trim(), model: draft.model.trim(), max_tokens: Number(draft.max_tokens) || null }
  delete next.key_configured
  const index = state.profiles.findIndex(item => item.id === id)
  if (index >= 0) state.profiles.splice(index, 1, next)
  else state.profiles.push(next)
  if (!state.active_model_id) state.active_model_id = id
  showModel.value = false
  notify(m('model.staged'))
}
function removeModel(item: Profile) { pendingDelete.value = item }
function confirmDelete() {
  const item = pendingDelete.value
  if (!item) return
  pendingDelete.value = null
  state.profiles = state.profiles.filter(profile => profile.id !== item.id)
  if (state.active_model_id === item.id) state.active_model_id = state.profiles[0]?.id || ''
}

// --- capture target selection ----------------------------------------------

const selection = useSelectionBinding(state, notify,
  (reason, active) => hold(reason, active), () => operationsLocked.value)

async function changeSelectionMode(event: Event) {
  const select = event.target as HTMLSelectElement
  const original = selection.selectionMode.value
  if (!selection.supportsBinding()) { select.value = original; return }
  if (!await discardReview()) { select.value = original; return }
  await selection.changeSelectionMode(select.value as SelectionMode, () => sync.refreshSelection(true))
  select.value = selection.selectionMode.value
}
async function chooseBinding() {
  if (bindingBusy.value || analysisBusy.value || calibrationBusy.value || cancelBusy.value
      || busy.value || languageBusy.value || !await discardReview()) return
  await selection.chooseBinding()
}

async function confirmBinding() {
  // The dialog is deliberately part of the busy lock, so this checks only the
  // per-operation flags instead of the global one.
  if (bindingBusy.value || analysisBusy.value || calibrationBusy.value || cancelBusy.value
      || busy.value || languageBusy.value || !await discardReview()) return
  await selection.confirmBinding(() => sync.refreshSelection(true))
}
async function calibrate() {
  if (operationsLocked.value || !await discardReview()) return
  await selection.calibrate(() => sync.refreshAnalysisProgress(), (value) => sync.setTracking(value))
}
const {
  selectionMode, desktopReady, bindingStatusText,
  bindingCandidates, selectedBindingId, showBinding,
} = selection

async function refreshBindingCandidates() {
  await selection.refreshBindingCandidates()
}

// --- analysis --------------------------------------------------------------

const canAnalyze = computed(() => !operationsLocked.value && !contextTooLong.value && (inputSource.value === 'text'
  ? !!textInput.value.trim() && !textTooLong.value : desktopReady.value))

async function runAnalysis(start: () => Promise<AnalysisResult>, phase: string, newTask = false) {
  return withLock('analysis-request', async () => {
    const previousPhase = state.phase
    const previousRevision = state.revision
    let accepted = false
    state.phase = phase
    try {
      if (!bridge()) throw m('bridge.unavailable')
      const result = checked(await start())
      accepted = true
      // Only trust this when no authoritative snapshot arrived meanwhile.
      if (state.revision === previousRevision) {
        state.task_id = result.task_id ?? (newTask ? null : state.task_id)
        if (newTask) state.input_source = inputSource.value
        state.failed_stage = null
        state.retryable_stages = []
        state.error = ''
        state.error_message = undefined
        if (newTask) state.context_stats = null
      }
      sync.setTracking('analysis')
      // Fetch the authoritative task/phase even if the worker finished first.
      await sync.refreshAnalysisProgress()
    } catch (error) { notify(errorMessage(error), true) }
    finally {
      if (!accepted && state.revision === previousRevision) state.phase = previousPhase
    }
  })
}

async function analyze() {
  if (!canAnalyze.value) return
  if (reviewDirty.value && !window.confirm(t('review.replaceConfirm'))) return
  const preferences = temporaryEnabled.value ? effectivePreferences.value : state.reply_preferences
  await runAnalysis(() => inputSource.value === 'text'
    ? bridge()!.analyze_text({ text: textInput.value, preferences: { ...preferences }, context: { ...context.value, ...(summarize.value ? { long_draft: true } : {}) }, intent: replyIntent.value })
    : bridge()!.analyze({ ...preferences }, { ...context.value }, replyIntent.value),
  inputSource.value === 'desktop' ? 'capturing' : 'judging', true)
}
async function submitReview() {
  if (!canSubmitReview.value || !state.review_id) return
  const payload = {
    streaming: streaming.value, review_id: state.review_id, messages: reviewMessages.value.map(m => ({ ...m })),
    preferences: { ...(temporaryEnabled.value ? effectivePreferences.value : state.reply_preferences) },
    context: reviewContext(), intent: replyIntent.value,
  }
  await runAnalysis(() => bridge()!.submit_review(payload), 'judging')
}
async function discardReview() {
  if (!state.review_id) return true
  if (reviewDirty.value && !window.confirm(t('review.replaceConfirm'))) return false
  try {
    checked(await bridge()!.discard_review(state.review_id))
    reviewPreviewImage.value = ''
    await sync.refreshAnalysisProgress()
    return true
  } catch (error) { notify(errorMessage(error), true); return false }
}
async function switchInput(source: 'desktop' | 'text') {
  if (source === inputSource.value || operationsLocked.value || !await discardReview()) return
  inputSource.value = source
}
async function navigateSettings() {
  if (!await discardReview()) return
  page.value = 'settings'
}
async function rewriteReply(index: number, action: string) {
  if (operationsLocked.value || !state.task_id) return
  await runAnalysis(() => bridge()!.rewrite_reply(state.task_id!, index, action, state.reply_revision ?? 0), 'rewriting')
}
async function undoReply(index: number) {
  if (operationsLocked.value || !state.task_id) return
  await withLock('analysis-request', async () => {
    try {
      checked(await bridge()!.undo_reply(state.task_id!, index, state.reply_revision ?? 0))
      await sync.refreshAnalysisProgress()
    } catch (error) { notify(errorMessage(error), true) }
  })
}
async function rankReplies() {
  if (operationsLocked.value || !state.task_id) return
  await runAnalysis(() => bridge()!.rank_replies(state.task_id!, state.reply_revision ?? 0), 'ranking')
}
async function cancelAnalysis() {
  // Cancelling must remain available while the analysis itself is running, so
  // this checks only the per-operation flags, not the global lock.
  if (!state.task_id || !analysisRunning.value || analysisBusy.value || cancelBusy.value) return
  await withLock('cancel', async () => {
    try {
      checked(await bridge()!.cancel_analysis(state.task_id!))
      sync.setTracking('analysis')
      await sync.refreshAnalysisProgress()
    } catch (error) { notify(errorMessage(error), true) }
  })
}
async function retryAnalysis(stage: RetryStage) {
  if (operationsLocked.value || !state.task_id || !retryStages.value.includes(stage)) return
  const taskId = state.task_id
  const phases: Record<RetryStage, string> = {
    capture: 'capturing', judge: 'judging', generate: 'generating', rank: 'ranking', rewrite: 'rewriting',
  }
  await runAnalysis(() => bridge()!.retry_analysis(taskId, stage, streaming.value), phases[stage])
}

// --- window, clipboard, settings save, updates -----------------------------

const {
  updateInfo, updateChecking, updateBusy, updatePercent, updateReady,
  updateRunning, updateStatusText, checkForUpdates, startUpdateDownload,
  cancelUpdateDownload, applyUpdateNow,
} = updates

async function toggleTopmost() {
  topmost.value = !topmost.value
  try { await bridge()?.set_on_top(topmost.value) } catch { /* browser preview */ }
}
async function selectActiveModel() {
  const api = bridge()
  if (!api) return
  await withLock('active-model', async () => {
    try { checked(await api.set_active_model(state.active_model_id)) }
    catch (error) { notify(errorMessage(error), true) }
  })
}
async function copyReply(reply: string) {
  try {
    const api = bridge()
    if (api) checked(await api.copy_text(reply))
    else await navigator.clipboard.writeText(reply)
    notify(m('replies.copied'))
  } catch { notify(m('replies.copyFailed'), true) }
}
async function saveSettings() {
  const api = bridge()
  if (!api) return
  await withLock('settings', async () => {
    try {
      const next = checked(await api.save_settings(JSON.stringify({
        jev_api_key: jevKey.value, clear_jev_key: clearJevKey.value,
        relationship: state.relationship,
        allowed_titles: state.allowed_titles,
        active_model_id: state.active_model_id,
        profiles: state.profiles,
        reply_preferences: { ...state.reply_preferences },
      })))
      sync.applyState(next)
      jevKey.value = ''
      clearJevKey.value = false
      page.value = 'home'
      notify(m('settings.saved'))
    } catch (error) { notify(errorMessage(error), true) }
  })
}

// --- result labels ---------------------------------------------------------

const intentLabels = computed<Record<string, string>>(() => ({
  confirm_you_care: t('intent.confirm_you_care'), vent_anger: t('intent.vent_anger'), request_action: t('intent.request_action'),
  seek_explanation: t('intent.seek_explanation'), casual_chat: t('intent.casual_chat'), close_topic: t('intent.close_topic'),
}))
const needLabels = computed<Record<string, string>>(() => ({ apology: t('need.apology'), action: t('need.action'), explanation: t('need.explanation'), care: t('need.care'), nothing: t('need.nothing') }))
const actionLabels = computed<Record<string, string>>(() => ({
  check_history: t('action.check_history'), apologize: t('action.apologize'), give_commitment: t('action.give_commitment'),
  explain: t('action.explain'), acknowledge: t('action.acknowledge'), say_less: t('action.say_less'), make_plan: t('action.make_plan'),
}))
const statusTone = computed(() => state.phase === 'error' ? 'danger' : state.phase === 'idle' ? 'neutral' : 'working')
const activeProfile = computed(() => state.profiles.find(p => p.id === state.active_model_id))
const endpointPlaceholder = computed(() => draft.protocol === 'anthropic'
  ? 'https://api.anthropic.com/v1'
  : draft.protocol === 'openai-responses'
    ? 'https://api.openai.com/v1'
    : 'https://api.example.com/v1')
function percent(value: number | null | undefined) { return value == null ? '—' : new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 0 }).format(value) }
function danger(value: number | null | undefined) { return value == null ? '—' : `${new Intl.NumberFormat(locale.value, { minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(value)}/9` }

watch([locale, () => state.version], () => {
  document.documentElement.lang = locale.value
  document.title = t('app.title', { version: state.version })
}, { immediate: true })

onMounted(() => {
  window.addEventListener('jev-capture', shortcutCapture)
  if (bridge()) void sync.loadState()
  else window.addEventListener('pywebviewready', () => { void sync.loadState() }, { once: true })
  window.setTimeout(() => { if (updates.updateInfo.value === null) void updates.checkForUpdates(false) }, 4000)
})
onBeforeUnmount(() => {
  window.removeEventListener('jev-capture', shortcutCapture)
  window.clearTimeout(toastTimer)
  window.clearTimeout(draftStatsTimer)
  models.dispose()
})
</script>

<template>
  <main class="app-shell">
    <header v-if="!state.compact" class="topbar">
      <div class="brand-lockup">
        <div class="brand-mark"><Sparkles :size="19" /></div>
        <div><div class="brand-name">Jev <span>{{ t('app.short') }}</span></div><div class="brand-caption">{{ t('app.caption') }}</div></div>
      </div>
      <div class="top-actions">
        <button class="icon-button" :class="{ selected: topmost }" :title="topmost ? t('common.unpin') : t('common.pin')" @click="toggleTopmost"><Eye :size="17" /></button>
        <button class="button button-quiet" @click="page === 'settings' ? page = 'home' : navigateSettings()"><Settings2 :size="16" /> {{ t('common.settings') }}</button>
      </div>
    </header>

    <section v-if="state.compact" class="mini-panel">
      <div class="mini-top"><strong>Jev</strong>
        <button class="button button-outline" :disabled="quickBusy" @click="toggleQuick('compact')">{{ t('quick.full') }}</button>
      </div>
      <p class="field-hint">{{ state.error || state.status }}</p>
      <p v-if="state.review_id">{{ t('review.ready') }}</p>
      <p v-for="(text, i) in state.stream_preview" :key="i" class="stream-draft">{{ text }}</p>
      <article class="surface mini-item" v-for="(reply, index) in state.suggestions" :key="index">
        <p>{{ reply.text }}</p>
        <button class="copy-button" @click="copyReply(reply.text)"><Copy :size="15" />{{ t('common.copy') }}</button>
      </article>
      <button v-if="inputSource === 'desktop' && !state.review_id" class="button button-primary" :disabled="!canAnalyze" @click="shortcutCaptureFromMini">{{ t('review.capture') }}</button>
    </section>
    <template v-else-if="page === 'home'">
      <button v-if="updateInfo?.update_available" class="update-banner" @click="navigateSettings">
        <Download :size="16" /><span>{{ t('update.banner', { version: updateInfo.latest_version }) }}</span><ArrowRight :size="15" />
      </button>
      <section v-if="moduleVisibility.welcome" class="welcome-row">
        <div><div class="eyebrow">{{ t('home.eyebrow') }} <span class="version-pill">v{{ state.version }}</span></div><h1>{{ t('home.title') }}</h1><p>{{ t('home.subtitle') }}</p></div>
        <div class="jev-badge"><ShieldCheck :size="18" /><span>{{ t('home.safety') }}</span></div>
      </section>

      <div class="quick-tools">
        <label><input type="checkbox" v-model="streaming" :disabled="operationsLocked" />{{ t('quick.stream') }}</label>
        <label :title="t('quick.hint')"><input type="checkbox" :checked="state.shortcut_active" :disabled="quickBusy || operationsLocked" @click.prevent="toggleQuick('shortcut')" />{{ t('quick.key') }} · Ctrl+Alt+J</label>
        <button class="button button-outline" :disabled="quickBusy || !!state.review_id" @click="toggleQuick('compact')">{{ t('quick.mini') }}</button>
      </div>
      <p v-if="state.shortcut_active" class="field-hint">{{ t('quick.hint') }}</p>
      <PersonalPanel :key="sessionEpoch" v-model:contact="contact" v-model:mask="mask" v-model:terms="terms"
        v-model:imitate="imitate" v-model:summarize="summarize" :profile="activeProfile" :disabled="operationsLocked"
        :background="context.background" :limit="textLimit" @notify="notify" @select="resetSession"
        @append="value => { context.background = value; notify(m('personal.added')) }" />
      <section class="surface input-source-panel">
        <div class="input-source-toggle" role="group" :aria-label="t('feature.inputSource')">
          <button class="button" :class="inputSource === 'desktop' ? 'button-primary' : 'button-outline'" :aria-pressed="inputSource === 'desktop'" :disabled="operationsLocked" @click="switchInput('desktop')">{{ t('feature.inputDesktop') }}</button>
          <button class="button" :class="inputSource === 'text' ? 'button-primary' : 'button-outline'" :aria-pressed="inputSource === 'text'" :disabled="operationsLocked" @click="switchInput('text')">{{ t('feature.inputText') }}</button>
        </div>
        <template v-if="inputSource === 'text'">
          <label class="field-label" for="analysis-text">{{ t('feature.textLabel') }}</label>
          <textarea id="analysis-text" v-model="textInput" rows="7" :disabled="operationsLocked" :placeholder="t('feature.textPlaceholder')" :aria-invalid="textTooLong" :aria-describedby="textTooLong ? 'text-input-hint text-input-count text-input-error' : 'text-input-hint text-input-count'"></textarea>
          <div class="field-hint text-input-meta"><span id="text-input-hint">{{ t('feature.textHint') }}</span><span id="text-input-count">{{ t('feature.textCount', { count: textCount, limit: pasteLimit }) }}</span></div>
          <p v-if="textTooLong" id="text-input-error" class="text-input-error" role="alert">{{ summarize ? t('review.capacityExceeded') : t('feature.textTooLong', { count: textCount, limit: pasteLimit }) }}</p>
        </template>
        <div class="temporary-heading">
          <button class="text-action" :aria-expanded="temporaryOpen" aria-controls="temporary-preferences" @click="temporaryOpen = !temporaryOpen"><ChevronDown :size="15" :class="{ collapsed: !temporaryOpen }" />{{ t('feature.temporaryPreferences') }}</button>
          <span>{{ temporaryEnabled ? t('feature.temporaryActive') : t('feature.usingDefaults') }}</span>
        </div>
        <div v-show="temporaryOpen" id="temporary-preferences">
          <label class="temporary-enable"><input v-model="temporaryEnabled" type="checkbox" :disabled="operationsLocked" />{{ t('feature.temporaryEnable') }}</label>
          <ReplyPreferencesFields :model-value="effectivePreferences" id-prefix="temporary" :disabled="operationsLocked || !temporaryEnabled" @update:model-value="temporaryOverrides = $event" />
          <p class="field-hint">{{ t('feature.temporaryHint') }}</p>
          <button class="button button-quiet" :disabled="operationsLocked" @click="temporaryOverrides = {}; temporaryEnabled = false">{{ t('feature.resetOverrides') }}</button>
        </div>
        <label class="field-label" for="reply-intent">{{ t('review.intent') }}</label>
        <div class="select-wrap"><select id="reply-intent" v-model="replyIntent" :disabled="operationsLocked"><option v-for="intent in replyIntentOptions" :key="intent" :value="intent">{{ t(`review.intent.${intent}`) }}</option></select></div>
        <ContextOptions v-model="context" :disabled="operationsLocked" :limit="textLimit" :stats="draftStats ?? state.context_stats" />
      </section>

      <section class="surface session-panel" style="padding: 16px">
        <button class="button button-outline" :disabled="!canResetSession || !bridge()" @click="requestNewSession">{{ t('session.new') }}</button>
        <p class="field-hint">{{ t('session.hint') }}</p>
        <div v-if="sessionConfirm" role="alert" class="session-confirm">
          <p>{{ t('session.confirm') }}</p>
          <button class="button button-primary" :disabled="!canResetSession" @click="resetSession">{{ t('session.new') }}</button>
          <button class="button button-outline" :disabled="sessionBusy" @click="sessionConfirm = false">{{ t('common.cancel') }}</button>
        </div>
      </section>

      <section v-if="state.review_id" class="surface review-panel">
        <h2>{{ t('review.title') }}</h2><p class="field-hint">{{ t('review.help') }}</p>
        <div class="context-summary" style="overflow-wrap: anywhere">
          <p>{{ t('session.prior', { count: unicodeLength(context.prior_text) }) }}</p>
          <p>{{ t('context.background') }}: {{ context.background || t('session.none') }}</p>
          <p v-if="draftStats">{{ t('context.appliedLimit', { limit: draftStats.message_limit ?? t('context.all') }) }} · {{ t('context.usedMessages', { count: draftStats.used_messages }) }} · {{ t('context.omittedMessages', { count: draftStats.omitted_messages }) }}</p>
        </div>
        <div v-if="state.input_source === 'desktop'" class="page-tools">
          <button class="button button-outline" :disabled="operationsLocked || reviewDirty" @click="addPage">{{ t('quick.earlier') }}</button>
          <span class="field-hint">{{ pageNotice || t('quick.pages') }}</span>
        </div>
        <details v-if="draftStatsCurrent && draftStats?.outgoing" class="outgoing-preview">
          <summary>{{ t('personal.preview') }} · {{ draftStats.characters }} {{ draftStats.summary ? ' · ' + t('personal.summary') : '' }}</summary>
          <pre>{{ draftStats.outgoing.relationship }}
{{ draftStats.outgoing.background }}</pre>
          <p v-for="(line, index) in draftStats.outgoing.messages" :key="index">{{ t(line.side === 'me' ? 'messages.me' : 'messages.other') }} · {{ line.text }}</p>
        </details>
        <MessageReview v-model="reviewMessages" :disabled="operationsLocked" :show-ocr-extras="showReviewOcrExtras" @preview="loadReviewPreview" />
        <figure v-if="reviewPreviewImage" class="review-preview"><img :src="reviewPreviewImage" :alt="t('review.preview')" /><figcaption class="field-hint">{{ t('review.previewCaption') }}</figcaption></figure>
        <p v-if="!reviewMessages.some(m => m.text.trim())" class="text-input-error" role="alert">{{ t('review.empty') }}</p>
        <p v-if="draftStats && !draftStatsWithinLimit" class="text-input-error" role="alert">{{ t('context.tooLong', { limit: textLimit }) }}</p>
        <p v-if="state.review_id && !draftCapacityOk" class="text-input-error" role="alert">{{ t('review.capacityExceeded') }}</p>
        <div class="reply-actions">
          <button class="button button-primary" :disabled="!canSubmitReview" @click="submitReview">{{ t('review.submit') }}</button>
          <button class="button button-outline" :disabled="operationsLocked" @click="reviewMessages = reviewOriginal.map(m => ({ ...m }))">{{ t('review.restore') }}</button>
          <button class="button button-outline" :disabled="!canAnalyze" @click="analyze">{{ t('review.recapture') }}</button>
          <button class="button button-outline" :disabled="operationsLocked" @click="discardReview">{{ t('common.cancel') }}</button>
        </div>
      </section>

      <section v-if="inputSource === 'desktop'" class="setup-card surface">
        <div class="setup-copy"><div class="setup-icon"><MessageCircle :size="18" /></div><div><h2>{{ t('capture.title') }}</h2><p>{{ bindingStatusText }}</p><p v-if="state.selection_binding?.reason && selectionMode === 'window'">{{ t(state.selection_binding.reason) }}</p></div></div>
        <div class="binding-controls">
          <label class="field-label" for="selection-mode">{{ t('binding.mode') }}</label>
          <div class="select-wrap"><select id="selection-mode" :value="selectionMode" :disabled="operationsLocked || typeof bridge()?.set_selection_mode !== 'function'" @change="changeSelectionMode"><option value="window">{{ t('binding.window') }}</option><option value="screen">{{ t('binding.screen') }}</option></select></div>
          <p class="field-hint">{{ t(selectionMode === 'window' ? 'binding.windowHelp' : 'binding.screenHelp') }}</p>
          <div class="setup-actions"><span v-if="desktopReady" class="ready-chip"><CheckCircle2 :size="15" />{{ t('capture.calibrated') }}</span><button v-if="selectionMode === 'window'" class="button button-outline" :disabled="operationsLocked || typeof bridge()?.get_binding_candidates !== 'function' || typeof bridge()?.confirm_binding !== 'function'" @click="chooseBinding">{{ t('binding.chooseWindow') }}</button><button class="button button-outline" :disabled="operationsLocked" @click="calibrate">{{ t('binding.reselect') }} <ArrowRight :size="15" /></button></div>
        </div>
      </section>

      <div class="content-grid" :class="{ 'single-module': !moduleVisibility.model }">
        <section class="surface analysis-card">
          <div class="section-heading"><div class="heading-icon blue"><Sparkles :size="17" /></div><div><h2>{{ t('analysis.title') }}</h2><p>{{ t(inputSource === 'text' ? 'feature.textAnalysisHelp' : 'analysis.help') }}</p></div></div>
          <div class="status-line" :class="statusTone"><span class="status-dot"><LoaderCircle v-if="state.phase !== 'idle' && state.phase !== 'error'" :size="15" class="spin" /><span v-else></span></span><span>{{ display(state.status_message ?? state.status) }}</span></div>
          <div class="stage-timings" style="display:flex; flex-wrap:wrap; gap:8px; margin:12px 0" aria-live="off">
            <span v-for="(elapsed, phase) in state.stage_timings" :key="phase">{{ timingLabels[phase] ?? phase }}: {{ (elapsed / 1000).toFixed(1) }} {{ t('experience.seconds') }}</span>
            <span v-if="state.active_stage">{{ t('experience.activeStage', { stage: timingLabels[state.active_stage] ?? state.active_stage, seconds: ((state.active_stage_elapsed_ms ?? 0) / 1000).toFixed(1) }) }}</span>
          </div>
          <p v-if="state.phase === 'ranking' && state.suggestions.length" class="field-hint ranking-hint">{{ t('experience.unranked') }}</p>
          <button class="button button-primary analyze-button" :disabled="!canAnalyze" @click="analyze"><Sparkles :size="17" />{{ analysisRunning || analysisBusy ? t('analysis.busy') : t(inputSource === 'text' ? 'review.parse' : 'review.capture') }}<ArrowRight v-if="!analysisRunning && !analysisBusy" :size="17" /></button>
          <div v-if="state.input_source" class="analysis-task-meta">
            <span>{{ t('feature.taskSource', { source: state.input_source === 'text' ? t('feature.inputText') : t('feature.inputDesktop') }) }}</span>
            <span v-if="!state.review_id">{{ t('review.intent') }}：{{ t(`review.intent.${state.task_intent ?? 'general'}`) }}</span>
          </div>
          <button v-if="analysisRunning && state.task_id" class="button button-outline cancel-analysis" :disabled="cancelBusy || analysisBusy" @click="cancelAnalysis"><X :size="15" />{{ cancelBusy ? t('feature.cancelling') : t('feature.cancelAnalysis') }}</button>
          <div v-if="!analysisRunning && (state.failed_stage || state.error || state.error_message || retryStages.length)" class="analysis-recovery" role="status">
            <p v-if="state.failed_stage">{{ t('feature.failedStage', { stage: stageLabels[state.failed_stage] ?? state.failed_stage }) }}</p>
            <p v-if="retryExplanation">{{ retryExplanation }}</p>
            <p v-if="state.error || state.error_message" class="analysis-error">{{ display(state.error_message ?? state.error) }}</p>
            <div v-if="state.task_id" class="retry-actions"><button v-for="stage in retryStages" :key="stage" class="button button-outline" :disabled="operationsLocked" @click="retryAnalysis(stage)"><RefreshCw :size="14" />{{ t('feature.retryStage', { stage: stageLabels[stage] }) }}</button></div>
          </div>
          <div class="privacy-note"><LockKeyhole :size="14" />{{ t(inputSource === 'text' ? 'feature.textPrivacy' : 'analysis.privacy') }}</div>
        </section>

        <section v-if="moduleVisibility.model" class="surface model-card">
          <div class="section-heading"><div class="heading-icon violet"><Cpu :size="17" /></div><div><h2>{{ t('model.title') }}</h2><p>{{ t('model.help') }}</p></div></div>
          <label class="field-label" for="active-model">{{ t('model.current') }}</label>
          <div class="select-wrap"><select id="active-model" v-model="state.active_model_id" :disabled="operationsLocked || !state.profiles.length" @change="selectActiveModel"><option value="" disabled>{{ t('model.choose') }}</option><option v-for="profile in state.profiles" :key="profile.id" :value="profile.id">{{ profile.name }} · {{ profile.model }}</option></select><ChevronDown :size="16" /></div>
          <div v-if="activeProfile" class="model-meta"><span class="online-dot"></span><span>{{ activeProfile.name }}</span><span class="meta-separator">/</span><span class="model-id">{{ activeProfile.model }}</span></div>
          <button class="text-action" @click="navigateSettings"><Settings2 :size="15" />{{ t('model.manage') }} <ArrowRight :size="14" /></button>
        </section>
      </div>

      <div v-if="moduleVisibility.messages || moduleVisibility.judgment" class="results-grid" :class="{ 'single-module': !moduleVisibility.messages || !moduleVisibility.judgment }">
        <section v-if="moduleVisibility.messages" class="surface result-card messages-card">
          <div class="result-heading"><div><span class="eyebrow">{{ t('messages.eyebrow') }}</span><h2>{{ t('messages.title') }}</h2></div><span class="count-pill">{{ t('messages.count', { count: state.preview.length }) }}</span></div>
          <div v-if="state.preview.length" class="message-list"><div v-for="(message, index) in state.preview" :key="index" class="message-row" :class="message.side"><span class="message-avatar">{{ message.side === 'me' ? t('messages.me') : t('messages.avatarOther') }}</span><div class="message-bubble"><span class="speaker">{{ message.side === 'me' ? t('messages.me') : t('messages.other') }}</span><span>{{ message.text }}</span></div></div></div>
          <div v-else class="empty-state"><div class="empty-icon"><MessageCircle :size="20" /></div><span>{{ t('messages.empty') }}</span></div>
        </section>
        <section v-if="moduleVisibility.judgment" class="surface result-card judgement-card">
          <div class="result-heading"><div><span class="eyebrow">{{ t('insight.eyebrow') }}</span><h2>{{ t('insight.title') }}</h2></div><span v-if="state.analysis" class="confidence-pill"><ShieldCheck :size="14" /> {{ t('common.done') }}</span></div>
          <template v-if="state.analysis">
            <div class="insight-primary"><div class="insight-label">{{ t('insight.intent') }}</div><div class="intent-value">{{ intentLabels[state.analysis.true_intent] || state.analysis.true_intent || '—' }}</div><div class="danger-meter"><span>{{ t('insight.danger') }}</span><strong>{{ danger(state.analysis.danger_level) }}</strong></div></div>
            <div class="insight-stats"><div><span>{{ t('insight.need') }}</span><strong>{{ needLabels[state.analysis.need] || state.analysis.need || '—' }}</strong></div><div><span>{{ t('insight.action') }}</span><strong>{{ actionLabels[state.analysis.best_action] || state.analysis.best_action || '—' }}</strong></div><div><span>{{ t('insight.reply') }}</span><strong>{{ percent(state.analysis.should_reply_now) }}</strong></div><div><span>{{ t('insight.resolved') }}</span><strong>{{ percent(state.analysis.tension_resolved) }}</strong></div></div>
            <div class="latency">{{ t('insight.latency', { count: state.analysis.latency_ms }) }}</div>
          </template>
          <div v-else class="empty-state"><div class="empty-icon"><ShieldCheck :size="20" /></div><span>{{ t('insight.empty') }}</span></div>
        </section>
      </div>

      <section class="surface suggestions-section">
        <div class="result-heading"><div><span class="eyebrow">{{ t('replies.eyebrow') }}</span><h2>{{ t('replies.title') }}</h2></div><span class="suggestion-caption">{{ t('replies.caption') }}</span></div>
        <div v-if="state.suggestions.length && state.ranking_valid === false" class="reply-actions"><p>{{ t('review.pendingRank') }}</p><button class="button button-outline" :disabled="operationsLocked" @click="rankReplies">{{ t('review.rank') }}</button></div>
        <p v-for="(text, index) in state.stream_preview" :key="index" class="stream-draft">{{ text }}</p>
        <div v-if="state.suggestions.length" class="suggestion-list">
          <article v-for="(suggestion, index) in state.suggestions" :key="index" class="suggestion-item">
            <span class="suggestion-number">0{{ index + 1 }}</span>
            <div class="suggestion-copy">
              <p>{{ suggestion.text }}<span v-if="suggestion.recommended" class="recommend-badge">{{ t('replies.recommended') }}</span><span v-if="state.reply_histories?.[index]" class="recommend-badge">{{ t('review.rewritten') }}</span></p>
              <div v-if="state.ranking_valid !== false" class="suggestion-confidence"><span>{{ t('replies.score') }} <strong>{{ percent(suggestion.probability) }}</strong></span><span v-if="suggestion.confidence !== null">{{ t('replies.confidence') }} <strong>{{ percent(suggestion.confidence) }}</strong></span></div>
              <div class="reply-actions rewrite-actions">
                <button v-for="action in rewriteActionOptions" :key="action" class="button button-outline" :disabled="operationsLocked" @click="rewriteReply(index, action)">{{ t(`review.${action}`) }}</button>
                <button v-if="state.reply_histories?.[index]" class="button button-outline" :disabled="operationsLocked" @click="undoReply(index)">{{ t('review.undo') }}</button>
              </div>
            </div>
            <button class="copy-button" @click="copyReply(suggestion.text)"><Copy :size="15" />{{ t('common.copy') }}</button>
          </article>
        </div>
        <div v-else-if="!state.stream_preview?.length" class="suggestion-empty"><Sparkles :size="16" />{{ state.profiles.length ? t('replies.empty') : t('replies.setup') }}<button class="inline-link" @click="navigateSettings">{{ t('replies.configure') }} <ArrowRight :size="13" /></button></div>
      </section>
    </template>

    <template v-else>
      <section class="settings-heading"><button class="back-button" :aria-label="t('common.back')" @click="page = 'home'"><ArrowLeft :size="17" /></button><div><div class="eyebrow">{{ t('settings.eyebrow') }}</div><h1>{{ t('common.settings') }}</h1><p>{{ t('settings.help') }}</p></div></section>
      <div class="settings-layout">
        <nav class="settings-nav"><a class="nav-item current"><ShieldCheck :size="16" /> {{ t('settings.judge') }} <ChevronRight :size="15" /></a><a class="nav-item"><Bot :size="16" /> {{ t('model.title') }} <ChevronRight :size="15" /></a><a class="nav-item"><MessageCircle :size="16" /> {{ t('settings.preferences') }} <ChevronRight :size="15" /></a><div class="nav-tip"><LockKeyhole :size="15" /><span>{{ t('settings.keyNote') }}</span></div></nav>
        <div class="settings-content">
          <section class="surface settings-panel module-visibility-panel">
            <h2>{{ t('layout.title') }}</h2>
            <p class="field-hint">{{ t('layout.hint') }}</p>
            <label v-for="item in optionalModules" :key="item.id" class="module-toggle" :for="`module-${item.id}`">
              <input :id="`module-${item.id}`" type="checkbox" :checked="moduleVisibility[item.id]" :disabled="visibilityBusy || busy" @change="changeModuleVisibility(item.id, $event)" />
              {{ t(item.label) }}
            </label>
            <p class="field-hint">{{ t('layout.core') }}</p>
            <button class="button button-outline" :disabled="visibilityBusy || busy" @click="setModuleVisibility({ ...defaultModules })">{{ t('layout.reset') }}</button>
          </section>
          <section class="surface settings-panel language-panel">
            <h2><label for="interface-language">{{ t('language.title') }}</label></h2>
            <div class="select-wrap"><select id="interface-language" :value="state.language" :disabled="languageBusy || busy" @change="changeLanguage">
              <option value="system">{{ t('language.system') }}</option>
              <option v-for="item in languages" :key="item.value" :value="item.value">{{ item.label }}</option>
            </select><ChevronDown :size="16" /></div>
            <p class="field-hint">{{ t('language.hint') }}</p>
          </section>
        <fieldset class="settings-content settings-fields" :disabled="operationsLocked">
          <section class="surface settings-panel">
            <div class="panel-heading"><div class="heading-icon blue"><ShieldCheck :size="17" /></div><div><h2>{{ t('settings.service') }}</h2><p>{{ t('settings.serviceHelp') }}</p></div><span class="required-tag">{{ t('settings.independent') }}</span></div>
            <label class="field-label" for="jev-key">Jev / TypeSafe API Key</label><div class="input-with-icon"><KeyRound :size="16" /><input id="jev-key" v-model="jevKey" :type="jevKeyVisible ? 'text' : 'password'" autocomplete="new-password" :placeholder="state.jev_key_configured ? t('key.savedHint') : t('key.jevPlaceholder')" /><button class="field-icon-button" :aria-label="jevKeyVisible ? t('key.hide') : t('key.show')" @click="jevKeyVisible = !jevKeyVisible"><EyeOff v-if="jevKeyVisible" :size="16" /><Eye v-else :size="16" /></button></div>
            <div class="field-hint"><span><span class="online-dot"></span>{{ state.jev_key_configured && !clearJevKey ? t('key.local') : t('key.jevOnly') }}</span><button v-if="state.jev_key_configured" class="danger-link" @click="clearJevKey = !clearJevKey">{{ clearJevKey ? t('key.undo') : t('key.clear') }}</button></div>
          </section>

          <section class="surface settings-panel models-panel">
            <div class="panel-heading"><div class="heading-icon violet"><Cpu :size="17" /></div><div><h2>{{ t('model.title') }}</h2><p>{{ t('model.protocolHelp') }}</p></div><span class="count-pill">{{ t('model.count', { count: state.profiles.length }) }}</span></div>
            <div v-if="state.profiles.length" class="configured-models"><article v-for="profile in state.profiles" :key="profile.id" class="configured-model" :class="{ active: profile.id === state.active_model_id }"><button class="radio-mark" :aria-label="t('common.select', { name: profile.name })" @click="state.active_model_id = profile.id"><Check v-if="profile.id === state.active_model_id" :size="13" /></button><button class="configured-main" @click="state.active_model_id = profile.id"><span class="configured-name">{{ profile.name }}<span v-if="profile.id === state.active_model_id" class="active-tag">{{ t('model.active') }}</span></span><span class="configured-model-id">{{ profile.model }}</span><span class="configured-endpoint">{{ profile.base_url }}</span></button><span class="key-state" :class="{ ready: profile.key_configured || !!profile.api_key }"><KeyRound :size="13" />{{ profile.key_required === false || localUrl(profile.base_url) ? t('key.notRequired') : profile.key_configured || profile.api_key ? t('key.configured') : t('key.missing') }}</span><button class="small-icon" :title="t('common.edit')" @click="editModel(profile)"><Settings2 :size="15" /></button><button class="small-icon delete-icon" :title="t('common.delete')" @click="removeModel(profile)"><Trash2 :size="15" /></button></article></div>
            <div v-else class="models-empty"><Bot :size="20" /><span>{{ t('model.empty') }}</span><small>{{ t('model.emptyHelp') }}</small></div>
            <button class="add-model-button" @click="addModel"><Plus :size="16" />{{ t('model.addConfig') }}</button>
          </section>

          <section class="surface settings-panel">
            <div class="panel-heading"><div class="heading-icon amber"><MessageCircle :size="17" /></div><div><h2>{{ t('settings.preferences') }}</h2><p>{{ t('settings.contextHelp') }}</p></div></div>
            <h3 class="reply-default-heading">{{ t('feature.defaultPreferences') }}</h3>
            <ReplyPreferencesFields v-model="state.reply_preferences" id-prefix="default" :disabled="operationsLocked" />
            <p class="field-hint">{{ t('feature.defaultPreferencesHint') }}</p>
            <label class="field-label" for="relationship">{{ t('settings.relationship') }}</label><textarea id="relationship" v-model="state.relationship" rows="3" :placeholder="t('settings.relationshipHint')"></textarea>
            <label class="field-label spaced" for="allowed-titles">{{ t('settings.allowlist') }}</label><input id="allowed-titles" class="plain-input" :value="state.allowed_titles.join('、')" :placeholder="t('settings.allowlistHint')" @input="state.allowed_titles = ($event.target as HTMLInputElement).value.replaceAll(',', '、').split('、').map(item => item.trim()).filter(Boolean)" />
            <div class="field-hint">{{ t('settings.allowlistHelp') }}</div>
          </section>

          </fieldset>
          <section class="surface settings-panel update-panel">
            <div class="panel-heading"><div class="heading-icon green"><RotateCw :size="17" /></div><div><h2>{{ t('update.title') }}</h2><p>{{ t('update.help') }}</p></div><span class="count-pill">v{{ state.version }}</span></div>
            <div class="update-row">
              <span class="update-status">{{ updateStatusText || t('update.idleHint') }}</span>
              <div class="update-actions">
                <button v-if="!updateReady && !updateRunning" class="button button-outline" :disabled="operationsLocked" @click="checkForUpdates()">
                  <LoaderCircle v-if="updateChecking" :size="15" class="spin" /><RefreshCw v-else :size="15" />{{ t('update.check') }}
                </button>
                <button v-if="updateReady" class="button button-primary" :disabled="updateBusy || analysisRunning || analysisBusy || busy || languageBusy || calibrationBusy || activeModelBusy || updateChecking" @click="applyUpdateNow">
                  <LoaderCircle v-if="updateBusy" :size="15" class="spin" /><RotateCw v-else :size="15" />{{ t('update.applyRestart') }}
                </button>
                <button v-if="updateRunning" class="button button-outline" :disabled="updateBusy" @click="cancelUpdateDownload"><X :size="15" />{{ t('update.cancel') }}</button>
              </div>
            </div>
            <div v-if="updatePercent !== null" class="update-progress"><div class="update-progress-fill" :style="{ width: updatePercent + '%' }"></div></div>
            <div v-if="updateInfo?.update_available && !updateRunning && !updateReady" class="update-available-row">
              <span>{{ t('update.availableLong', { version: updateInfo.latest_version }) }}</span>
              <button class="button button-primary" :disabled="operationsLocked || updateInfo.installable !== true" @click="startUpdateDownload"><Download :size="15" />{{ t('update.download') }}</button>
            </div>
            <p v-if="updateInfo?.update_available && updateInfo.installable !== true" class="text-input-error" role="alert">{{ t('update.checksumRequired') }}</p>
            <p class="field-hint">{{ t('update.privacyNote') }}</p>
          </section>
          <div class="save-bar"><span><LockKeyhole :size="14" />{{ t('settings.storage') }}</span><button class="button button-primary" :disabled="operationsLocked" @click="saveSettings"><LoaderCircle v-if="busy" :size="16" class="spin" /><Save v-else :size="16" />{{ busy ? t('settings.saving') : t('settings.save') }}</button></div>
        </div>
      </div>
    </template>

    <footer v-if="!state.compact" class="app-footer"><span>{{ t('app.name') }} <span class="footer-divider">·</span> {{ t('footer.promise') }}</span><button @click="notify(m('footer.notice'))"><CircleHelp :size="14" /> {{ t('footer.help') }}</button></footer>

    <div v-if="showModel" class="modal-backdrop">
      <section class="model-dialog" role="dialog" aria-modal="true" :aria-label="editingId ? t('model.edit') : t('model.add')">
        <header class="dialog-header"><div><div class="dialog-kicker">{{ t('model.eyebrow') }}</div><h2>{{ editingId ? t('model.edit') : t('model.add') }}</h2></div><button class="small-icon" :aria-label="t('common.close')" @click="showModel = false"><X :size="19" /></button></header>
        <div class="dialog-scroll">
          <label class="field-label" for="provider">{{ t('model.provider') }}</label><div class="select-wrap provider-select"><select id="provider" :value="draftPreset" @change="chooseProvider(($event.target as HTMLSelectElement).value)"><option v-for="preset in state.provider_presets || []" :key="preset.id" :value="preset.id">{{ preset.name }}</option><option value="custom">{{ t('model.presetCustom') }}</option></select><ChevronDown :size="16" /></div>
          <p v-if="selectedPreset" class="field-hint">{{ t('model.presetAuto') }}</p>
          <p v-if="selectedPreset?.key_site" class="field-hint">{{ t('model.keyHint', { site: selectedPreset.key_site }) }}</p>
          <p v-if="draftPreset === 'ark'" class="field-hint">{{ t('model.arkHint') }}</p>
          <p v-if="localUrl(draft.base_url)" class="field-hint">{{ t('model.localNoKey') }}</p>
          <template v-if="draftPreset === 'custom'"><label class="field-label" for="protocol">{{ t('model.protocolField') }}</label><div class="select-wrap"><select id="protocol" v-model="draft.protocol"><option value="openai-chat">openai-chat</option><option value="openai-responses">openai-responses</option><option value="anthropic">anthropic</option></select><ChevronDown :size="16" /></div></template>
          <label class="field-label" for="provider-name">{{ t('model.displayName') }}</label><input id="provider-name" v-model="draft.name" class="plain-input" :placeholder="t('model.displayHint')" />
          <label class="field-label" for="base-url">{{ t('model.url') }}</label><input id="base-url" v-model="draft.base_url" class="plain-input" :placeholder="endpointPlaceholder" autocomplete="url" />
          <label class="field-label" for="model-key">API Key</label><div class="key-entry-row"><div class="input-with-icon key-input"><KeyRound :size="16" /><input id="model-key" v-model="draft.api_key" :type="draftKeyVisible ? 'text' : 'password'" autocomplete="new-password" :placeholder="editingId && draft.key_configured ? t('key.savedHint') : t('key.modelPlaceholder')" /><button class="field-icon-button" :aria-label="draftKeyVisible ? t('key.hide') : t('key.show')" @click="draftKeyVisible = !draftKeyVisible"><EyeOff v-if="draftKeyVisible" :size="16" /><Eye v-else :size="16" /></button></div><button class="button button-outline test-button" :disabled="testing || !draft.base_url || !draft.model" @click="testConnection"><LoaderCircle v-if="testing" :size="15" class="spin" /><span v-else>{{ t('model.test') }}</span></button></div>
          <label class="field-label" for="model-name">{{ t('model.name') }}</label>
          <div class="model-name-wrap">
            <input id="model-name" ref="modelNameInput" v-model="draft.model" class="plain-input" :placeholder="t('model.nameHint')" autocomplete="off"
              @focus="modelOptions.length && (showModelList = true)"
              @input="modelListIndex = -1; showModelList = !!filteredModelOptions().length"
              @blur="closeModelList()"
              @keydown="onModelNameKeydown" />
            <button v-if="modelOptions.length" class="field-icon-button" tabindex="-1" :aria-label="t('model.expand')"
              @mousedown.prevent="showModelList = !showModelList" @click="modelNameInput?.focus()"><ChevronDown :size="16" /></button>
            <ul v-if="showModelList && filteredModelOptions().length" class="model-dropdown" @mousedown.prevent>
              <li v-for="(model, index) in filteredModelOptions()" :key="model" :class="{ selected: index === modelListIndex }"
                @mouseenter="modelListIndex = index" @mousedown.prevent="chooseModel(model)">{{ model }}</li>
            </ul>
          </div>
          <div class="model-list-row"><span :class="{ 'success-text': modelOptions.length }"><LoaderCircle v-if="modelBusy" :size="13" class="spin" /><CheckCircle2 v-else-if="modelOptions.length" :size="13" /><span v-else class="soft-dot"></span>{{ display(modelStatus) }}</span><button class="refresh-button" :disabled="modelBusy || !canFetchModels()" @click="refreshModels()"><RefreshCw :size="14" :class="{ spin: modelBusy }" />{{ t('model.refresh') }}</button></div>
          <div class="advanced-heading"><span>{{ t('model.advanced') }}</span><span class="muted">{{ t('common.optional') }}</span></div>
          <label class="field-label" for="max-tokens">{{ t('model.tokens') }}</label><div class="token-input-wrap"><input id="max-tokens" v-model.number="draft.max_tokens" class="plain-input" type="number" min="1" max="131072" :placeholder="t('model.defaultTokens')" /><span>tokens</span></div>
          <div class="token-presets"><button v-for="amount in [800, 2000, 4000, 8000]" :key="amount" @click="draft.max_tokens = amount">{{ amount.toLocaleString(locale) }}</button></div>
        </div>
        <footer class="dialog-footer"><span class="dialog-safe"><LockKeyhole :size="14" />{{ t('model.keyStorage') }}</span><div><button class="button button-quiet" @click="showModel = false">{{ t('common.cancel') }}</button><button class="button button-primary" @click="saveModel"><Check :size="16" />{{ t('common.save') }}</button></div></footer>
      </section>
    </div>
    <div v-if="showBinding" class="modal-backdrop" @keydown.esc="!bindingBusy && (showBinding = false)">
      <section class="model-dialog confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="binding-dialog-title">
        <header class="dialog-header"><h2 id="binding-dialog-title">{{ t('binding.confirmTitle') }}</h2><button class="small-icon" :disabled="bindingBusy" :aria-label="t('common.close')" @click="showBinding = false"><X :size="19" /></button></header>
        <div class="dialog-scroll">
          <p class="field-hint">{{ t('binding.confirmHelp') }}</p>
          <label v-for="candidate in bindingCandidates" :key="candidate.id" class="binding-candidate"><input v-model="selectedBindingId" type="radio" name="binding-candidate" :value="candidate.id" :disabled="bindingBusy" />{{ candidate.title }}</label>
          <p v-if="!bindingBusy && !bindingCandidates.length" class="field-hint">{{ t('binding.noCandidates') }}</p>
          <button class="button button-outline" :disabled="bindingBusy" @click="refreshBindingCandidates"><RefreshCw :size="15" />{{ t('binding.refresh') }}</button>
        </div>
        <footer class="dialog-footer"><button class="button button-quiet" :disabled="bindingBusy" @click="showBinding = false">{{ t('common.cancel') }}</button><button class="button button-primary" :disabled="bindingBusy || !selectedBindingId" @click="confirmBinding"><LoaderCircle v-if="bindingBusy" :size="15" class="spin" />{{ t('binding.confirm') }}</button></footer>
      </section>
    </div>
    <div v-if="pendingDelete" class="modal-backdrop" @keydown.esc="pendingDelete = null">
      <section class="model-dialog confirm-dialog" role="alertdialog" aria-modal="true" :aria-label="t('common.delete')">
        <div class="dialog-header"><h2>{{ t('model.confirmDelete', { name: pendingDelete.name }) }}</h2></div>
        <footer class="dialog-footer"><button class="button button-quiet" @click="pendingDelete = null">{{ t('common.cancel') }}</button><button class="button button-primary" @click="confirmDelete">{{ t('common.delete') }}</button></footer>
      </section>
    </div>
    <Transition name="toast"><div v-if="toast" class="toast-message" :class="{ error: toastError }"><CheckCircle2 v-if="!toastError" :size="17" /><CircleHelp v-else :size="17" />{{ display(toast) }}</div></Transition>
  </main>
</template>

<style>
.binding-controls{min-width:240px;max-width:100%}
.binding-candidate{display:flex;align-items:center;gap:10px;padding:10px 0;color:#45596f;font-size:13px;overflow-wrap:anywhere}
.setup-card{flex-wrap:wrap;gap:16px}
.settings-fields{min-width:0;margin:0;padding:0;border:0}
.input-source-panel{padding:17px 19px;margin-bottom:14px}
.input-source-toggle,.retry-actions,.reply-actions{display:flex;flex-wrap:wrap;gap:8px}
.content-grid.single-module,.results-grid.single-module{grid-template-columns:minmax(0,1fr)}
.module-toggle{display:flex;align-items:center;gap:10px;margin:14px 0;font-size:13px;color:#52647b}
.module-toggle input{width:16px;height:16px;accent-color:#1499ef}
.reply-actions .button{font-size:11px;padding:8px 10px}
.review-panel{padding:24px;margin-bottom:20px}.review-panel h2{font-size:18px;margin:0}.rewrite-actions{margin-top:12px}
.text-input-meta{gap:12px;align-items:flex-start;line-height:1.6}
.text-input-meta span:last-child{flex-shrink:0}
.text-input-error{color:#bc5d55;font-size:12px;line-height:1.6}
.reply-preference-fields{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.temporary-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:12px}
.temporary-heading .text-action{margin:0}
.temporary-heading>span{color:#8593a4;font-size:11px}
.temporary-heading .collapsed{transform:rotate(-90deg)}
.temporary-enable{display:flex;align-items:center;gap:8px;margin-top:14px;color:#52647b;font-size:12px}
.reply-default-heading{margin:16px 0 0;color:#52647b;font-size:12px}
.analysis-task-meta{display:flex;flex-wrap:wrap;gap:6px 12px;margin-top:10px;color:#8593a4;font-size:10px;overflow-wrap:anywhere}
.cancel-analysis{width:100%;margin-top:10px}
.analysis-recovery{margin-top:12px;color:#bc5d55;font-size:12px;overflow-wrap:anywhere}
.analysis-recovery p{margin:0 0 8px;white-space:pre-wrap}
.retry-actions .button{font-size:11px;padding:8px 10px}
@media(max-width:760px){.reply-preference-fields{grid-template-columns:1fr}.text-input-meta{flex-direction:column;gap:4px}}
.update-banner{display:flex;align-items:center;gap:10px;width:100%;margin-bottom:14px;padding:10px 16px;border:1px solid #bcd9ef;border-radius:12px;background:linear-gradient(90deg,#eaf6ff,#f6fbff);color:#1f6fa8;font-size:13px;font-weight:600;cursor:pointer;text-align:left}
.update-banner:hover{background:#e0f1fd}
.update-panel .update-row{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:4px}
.update-panel .update-status{font-size:13px;color:#45596f}
.update-panel .update-actions{display:flex;gap:8px;flex-shrink:0}
.update-progress{height:6px;border-radius:999px;background:#e6edf4;overflow:hidden;margin-top:10px}
.update-progress-fill{height:100%;border-radius:999px;background:#2f8fd0;transition:width .3s ease}
.update-available-row{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:10px;font-size:13px;color:#1f6fa8;font-weight:600}
.heading-icon.green{background:#e5f6ec;color:#1f9d55}
.model-name-wrap{position:relative}
.model-name-wrap .plain-input{width:100%;padding-right:42px}
.model-name-wrap .field-icon-button{position:absolute;right:6px;top:50%;transform:translateY(-50%)}
.model-dropdown{position:absolute;z-index:10;left:0;right:0;top:calc(100% + 4px);max-height:220px;overflow-y:auto;margin:0;padding:5px;list-style:none;border:1px solid #dfe7ef;border-radius:9px;background:#fff;box-shadow:0 10px 30px rgba(30,49,72,.14)}
.model-dropdown li{padding:8px 10px;border-radius:6px;color:#45596f;font-size:12px;cursor:pointer}
.model-dropdown li.selected{background:#eaf6ff;color:#2585bf}
.suggestion-copy{flex:1;min-width:0}
.suggestion-copy p{display:block;margin:0}
.recommend-badge{display:inline-flex;align-items:center;margin-left:8px;padding:2px 7px;border-radius:10px;background:#fff0ef;color:#d94d49;font-size:9px;font-weight:700;vertical-align:1px}
.suggestion-confidence{display:flex;flex-wrap:wrap;gap:12px;margin-top:5px;color:#8292a3;font-size:10px}
.suggestion-confidence strong{color:#4d7595;font-weight:700}
</style>
