import type { ReviewMessage } from './MessageReview.vue'

export type ReplyIntent = 'general' | 'decline' | 'clarify' | 'close' | 'deescalate'
export type RewriteAction = 'regenerate' | 'shorter' | 'natural' | 'gentle'
// Fallbacks for a bridge-less browser preview only. The backend publishes the
// authoritative lists via get_state, so these must stay in sync with
// jev_windows.reply_intent.INTENTS and deepseek_client.REWRITE_INSTRUCTIONS.
export const fallbackReplyIntents: ReplyIntent[] = ['general', 'decline', 'clarify', 'close', 'deescalate']
export const fallbackRewriteActions: RewriteAction[] = ['shorter', 'natural', 'gentle', 'regenerate']

export function draftWithinCapacity(
  messages: ReviewMessage[],
  maxMessages: number,
  maxCharacters: number,
): boolean {
  if (messages.length > maxMessages) return false
  let characters = 0
  for (const message of messages) {
    characters += Array.from(message.text).length
    if (characters > maxCharacters) return false
  }
  return true
}