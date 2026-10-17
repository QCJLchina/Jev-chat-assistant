/**
 * Named reasons why the UI is locked.
 *
 * The previous implementation OR-ed thirteen independent booleans together, so
 * adding an async operation meant editing one long expression and nothing
 * recorded which operation actually held the lock. Callers now register a
 * reason and release it when they finish, and the lock is derived from the set.
 */
import { computed, ref } from 'vue'

export type LockReason =
  | 'binding' | 'analysis' | 'calibration' | 'calibrating' | 'analysis-request'
  | 'cancel' | 'active-model' | 'settings' | 'language' | 'visibility'
  | 'update-download' | 'update-check' | 'update-apply' | 'session'

export function useBusyLock(extraReasons: () => string[]) {
  const reasons = ref<Set<LockReason>>(new Set())

  const locked = computed(() => reasons.value.size > 0 || extraReasons().length > 0)

  function hold(reason: LockReason, active: boolean) {
    const next = new Set(reasons.value)
    if (active) next.add(reason)
    else next.delete(reason)
    reasons.value = next
  }

  /** Run `body` while `reason` is held, releasing it even when `body` throws. */
  async function withLock<T>(reason: LockReason, body: () => Promise<T>): Promise<T | undefined> {
    hold(reason, true)
    try { return await body() }
    finally { hold(reason, false) }
  }

  return { locked, hold, withLock, reasons }
}