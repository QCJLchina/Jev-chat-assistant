export type MessageLimit = null | 10 | 20 | 50
export type AnalysisContext = { personal?: import('./types').Personal; long_draft?: boolean; prior_text: string; background: string; message_limit: MessageLimit }
export type ContextStats = {
  summary?: string
  outgoing?: { relationship: string; background: string; messages: { side: string; text: string }[] }
  total_messages: number; used_messages: number; characters: number
  message_limit: MessageLimit; omitted_messages: number
}
export type SelectionMode = 'window' | 'screen'
export type SelectionBinding = {
  status: 'bound' | 'needs_confirmation' | 'invalid' | 'none'
  display_name?: string; reason?: string
}
export type BindingCandidate = { id: string; title: string }
export type InputLimits = { text: number; draft_messages: number; draft_characters: number }
// Fallbacks for a bridge-less browser preview only. The backend publishes the
// authoritative budgets via `limits`; these must never be treated as real limits
// and must stay equal to jev_windows/state.py LIMITS.
export const fallbackLimits: InputLimits = { text: 20_000, draft_messages: 20_000, draft_characters: 200_000 }
export const defaultContext: AnalysisContext = { prior_text: '', background: '', message_limit: null }
export const unicodeLength = (text: string) => Array.from(text).length