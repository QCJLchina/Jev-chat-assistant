import type { BridgeResult, Language, Locale, Message } from './i18n'
import type { ReviewMessage } from './MessageReview.vue'
import type { ReplyIntent, RewriteAction } from './review'
import type { ReplyPreferences } from './replyPreferences'
import type {
  AnalysisContext, BindingCandidate, ContextStats, InputLimits,
  SelectionBinding, SelectionMode,
} from './contextOptions'

export type { BindingCandidate, SelectionMode } from './contextOptions'

export type Contact = { id: string; name: string; relationship: string; notes: string; tone: string }
export type Personal = Omit<Contact, 'id' | 'name'> & { mask: boolean; terms: string; imitate: boolean; summarize: boolean }
export const blankContact = (): Contact => ({ id: '', name: '', relationship: '', notes: '', tone: '' })

export type ProviderPreset = {
  id: string; name: string; base_url: string; protocol: string
  default_model: string; models: string[]; key_site: string; local: boolean
}
export type OptionalModule = 'welcome' | 'model' | 'messages' | 'judgment'
export type ModuleVisibility = Record<OptionalModule, boolean>
export const defaultModules: ModuleVisibility = { welcome: true, model: true, messages: true, judgment: true }
export const optionalModules: { id: OptionalModule; label: string }[] = [
  { id: 'welcome', label: 'layout.welcome' }, { id: 'model', label: 'model.title' },
  { id: 'messages', label: 'messages.title' }, { id: 'judgment', label: 'insight.title' },
]

export type Profile = {
  id: string; name: string; base_url: string; model: string; max_tokens: number | null
  key_configured?: boolean; key_required?: boolean; api_key?: string; protocol: string
}
export type Suggestion = {
  text: string; probability: number | null; confidence: number | null; recommended: boolean
}
export type RetryStage = 'capture' | 'judge' | 'generate' | 'rank' | 'rewrite'
export type AnalysisResult = BridgeResult & { task_id?: string }
export type UpdateInfo = {
  update_available: boolean; latest_version: string; current_version: string
  download_url: string; size: number; sha256?: string; installable?: boolean
  blocked_reason?: string | null
}

export type UiState = {
  limits?: InputLimits
  stage_timings?: Record<string, number>
  active_stage?: string | null
  active_stage_elapsed_ms?: number
  module_visibility?: ModuleVisibility
  language: Language; resolved_language: Locale; status_message?: Message; error_message?: Message
  revision: number; status: string; phase: string; preview: { side: string; text: string }[]
  stream_preview?: string[]; compact?: boolean; shortcut_active?: boolean
  analysis: Record<string, any> | null; suggestions: Suggestion[]; error: string
  selection_mode?: SelectionMode; selection_binding?: SelectionBinding; selection_revision?: number
  context_stats?: ContextStats | null
  version: string; chat_rect: Record<string, number> | null; jev_key_configured: boolean
  relationship: string; allowed_titles: string[]; profiles: Profile[]; active_model_id: string
  provider_presets?: ProviderPreset[]; update_info?: UpdateInfo | null
  reply_preferences: ReplyPreferences; task_id: string | null; input_source: 'desktop' | 'text' | null
  failed_stage: RetryStage | null; retryable_stages: RetryStage[]
  review_id?: string | null; review_messages?: ReviewMessage[]; task_intent?: ReplyIntent
  reply_intents?: ReplyIntent[]; rewrite_actions?: RewriteAction[]
  reply_revision?: number; reply_histories?: number[]; ranking_valid?: boolean
}

export type SelectionState = {
  selection_mode: SelectionMode; selection_binding: SelectionBinding
  selection_revision: number; chat_rect: UiState['chat_rect']
}

export type Progress = { revision: number, limits?: InputLimits } & Partial<Pick<UiState,
  | 'status' | 'phase' | 'preview' | 'analysis' | 'suggestions' | 'stream_preview' | 'error'
  | 'status_message' | 'error_message' | 'update_info' | 'task_id' | 'input_source'
  | 'failed_stage' | 'retryable_stages' | 'context_stats'
  | 'selection_mode' | 'selection_binding' | 'selection_revision' | 'chat_rect'
  | 'review_id' | 'review_messages' | 'task_intent'
  | 'stage_timings' | 'active_stage' | 'active_stage_elapsed_ms'
  | 'reply_revision' | 'reply_histories' | 'ranking_valid'>>

export type Bridge = {
  set_module_visibility(changes: Partial<ModuleVisibility>): Promise<BridgeResult & { module_visibility: ModuleVisibility }>
  set_language(language: Language): Promise<BridgeResult & { language: Language; resolved_language: Locale }>
  get_state(): Promise<UiState>
  get_progress(knownRevision: number): Promise<Progress>
  fetch_models(payload: string): Promise<BridgeResult & { models: string[] }>
  test_model(payload: string): Promise<BridgeResult & { message: string; message_message?: Message }>
  save_settings(payload: string): Promise<UiState & BridgeResult>
  start_calibration(mode?: SelectionMode): Promise<BridgeResult>
  get_selection_state?(): Promise<SelectionState>
  set_selection_mode?(mode?: SelectionMode): Promise<BridgeResult>
  get_binding_candidates?(): Promise<BridgeResult & { candidates: BindingCandidate[] }>
  confirm_binding?(id?: string): Promise<BridgeResult>
  analyze(preferences?: Partial<ReplyPreferences>, context?: AnalysisContext, intent?: ReplyIntent): Promise<AnalysisResult>
  analyze_text(payload: { text: string; preferences: ReplyPreferences; context?: AnalysisContext; intent?: ReplyIntent }): Promise<AnalysisResult>
  set_shortcut(enabled: boolean): Promise<BridgeResult & { active: boolean }>
  set_compact(enabled: boolean): Promise<BridgeResult & { compact: boolean }>
  contact_book(action: string, payload: Partial<Contact>): Promise<BridgeResult & {contacts: Contact[]; id?: string}>
  describe_image(payload: {id: string; model: string; base_url: string; data: string; confirmed: boolean; mask: boolean}): Promise<BridgeResult & {text: string}>
  add_page(id: string): Promise<BridgeResult & { overlap: number }>
  submit_review(payload: { streaming?: boolean; review_id: string; messages: ReviewMessage[]; preferences: ReplyPreferences; context: AnalysisContext; intent: ReplyIntent }): Promise<AnalysisResult>
  preview_review(payload: { review_id: string; messages: ReviewMessage[]; context: AnalysisContext }): Promise<BridgeResult & { context_stats: ContextStats }>
  reset_session(): Promise<BridgeResult & Progress>
  get_review_preview(reviewId: string, messageId: string): Promise<BridgeResult & { image: string | null }>
  discard_review(reviewId: string): Promise<BridgeResult>
  rewrite_reply(taskId: string, index: number, action: string, revision: number): Promise<AnalysisResult>
  undo_reply(taskId: string, index: number, revision: number): Promise<BridgeResult>
  rank_replies(taskId: string, revision: number): Promise<AnalysisResult>
  cancel_analysis(taskId: string): Promise<BridgeResult>
  retry_analysis(taskId: string, stage: RetryStage, streaming?: boolean): Promise<AnalysisResult>
  set_on_top(value: boolean): Promise<{ ok: boolean }>
  set_active_model(profileId: string): Promise<BridgeResult>
  copy_text(value: string): Promise<BridgeResult>
  check_for_updates(): Promise<BridgeResult & UpdateInfo>
  download_update(): Promise<BridgeResult>
  cancel_update(): Promise<BridgeResult>
  apply_update(): Promise<BridgeResult>
}

declare global { interface Window { pywebview?: { api: Bridge } } }

/** The bridge, or undefined in a browser preview without the pywebview host. */
export const bridge = () => window.pywebview?.api