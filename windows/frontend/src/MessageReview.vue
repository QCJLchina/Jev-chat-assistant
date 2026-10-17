<script setup lang="ts">
import { computed, ref } from 'vue'
import { t } from './i18n'

export type ReviewMessage = {
  side: 'me' | 'other'
  text: string
  id?: string
  confidence?: number | null
  hints?: string[]
  preview?: boolean
}

const props = defineProps<{
  modelValue: ReviewMessage[]
  disabled?: boolean
  showOcrExtras?: boolean
}>()
const emit = defineEmits<{
  'update:modelValue': [value: ReviewMessage[]]
  preview: [messageId: string]
}>()

const messages = computed(() => props.modelValue)
const swapBackup = ref<ReviewMessage[] | null>(null)

function update(index: number, field: keyof ReviewMessage, value: string) {
  const next = props.modelValue.map(m => ({ ...m }))
  next[index] = { ...next[index], [field]: value }
  emit('update:modelValue', next)
}

function move(index: number, offset: number) {
  const next = [...props.modelValue]
  const [item] = next.splice(index, 1)
  next.splice(index + offset, 0, item!)
  emit('update:modelValue', next)
}

function addMessage() {
  emit('update:modelValue', [...messages.value, { side: 'other', text: '' }])
}

function hintLabel(hint: string) {
  const key = `review.hint.${hint}`
  const text = t(key)
  return text === key ? hint : text
}

function swapAll() {
  if (!window.confirm(t('review.swapConfirm'))) return
  swapBackup.value = messages.value.map(m => ({ ...m }))
  emit('update:modelValue', messages.value.map(m => ({
    ...m,
    side: m.side === 'me' ? 'other' : 'me',
  })))
}

function undoSwap() {
  if (!swapBackup.value) return
  emit('update:modelValue', swapBackup.value.map(m => ({ ...m })))
  swapBackup.value = null
}
</script>

<template>
  <div class="review-messages">
    <div v-if="showOcrExtras" class="review-toolbar">
      <button class="button button-outline" type="button" :disabled="disabled || !messages.length" @click="swapAll">{{ t('review.swapAll') }}</button>
      <button v-if="swapBackup" class="button button-outline" type="button" :disabled="disabled" @click="undoSwap">{{ t('review.swapUndo') }}</button>
    </div>
    <div v-for="(message, index) in messages" :key="message.id || `row-${index}`" class="review-row">
      <div class="review-row-head">
        <label :for="`review-side-${index}`">{{ index + 1 }} · {{ t('review.speaker') }}</label>
        <div v-if="showOcrExtras && message.hints?.length" class="review-hints" role="status">
          <span v-for="hint in message.hints" :key="hint" class="review-hint">{{ hintLabel(hint) }}</span>
        </div>
      </div>
      <select :id="`review-side-${index}`" :value="message.side" :disabled="disabled" @change="update(index, 'side', ($event.target as HTMLSelectElement).value)">
        <option value="me">{{ t('messages.me') }}</option><option value="other">{{ t('messages.other') }}</option>
      </select>
      <label :for="`review-text-${index}`">{{ t('review.body') }}</label>
      <textarea :id="`review-text-${index}`" :value="message.text" rows="3" :disabled="disabled" @input="update(index, 'text', ($event.target as HTMLTextAreaElement).value)"></textarea>
      <p v-if="showOcrExtras && message.confidence != null" class="field-hint">{{ t('review.confidence', { value: Math.round(message.confidence * 100) }) }}</p>
      <p v-else-if="showOcrExtras && message.id && message.confidence === undefined" class="field-hint">{{ t('review.confidenceUnknown') }}</p>
      <div class="review-actions">
        <button v-if="showOcrExtras && message.preview && message.id" class="button button-outline" type="button" :disabled="disabled" @click="emit('preview', message.id!)">{{ t('review.preview') }}</button>
        <button v-else-if="showOcrExtras && message.id && message.preview === false" class="button button-outline" type="button" disabled>{{ t('review.previewUnavailable') }}</button>
        <button v-else-if="showOcrExtras && !message.id" class="button button-outline" type="button" disabled>{{ t('review.noPreview') }}</button>
        <button class="button button-outline" :disabled="disabled || index === 0" @click="move(index, -1)">{{ t('review.up') }}</button>
        <button class="button button-outline" :disabled="disabled || index === messages.length - 1" @click="move(index, 1)">{{ t('review.down') }}</button>
        <button class="button button-outline" :disabled="disabled" @click="emit('update:modelValue', messages.filter((_, i) => i !== index))">{{ t('common.delete') }}</button>
      </div>
    </div>
    <p v-if="!messages.length" role="status">{{ t('review.empty') }}</p>
    <button class="button button-outline" :disabled="disabled" @click="addMessage">{{ t('review.add') }}</button>
  </div>
</template>

<style scoped>
.review-messages{display:grid;gap:14px;margin:14px 0;max-height:560px;overflow:auto}
.review-toolbar{display:flex;flex-wrap:wrap;gap:8px}
.review-row{display:grid;gap:8px;padding:12px;border:1px solid #e6edf4;border-radius:12px}
.review-row-head{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between}
.review-row label{font-size:12px;color:#52647b}
.review-hints{display:flex;flex-wrap:wrap;gap:6px}
.review-hint{font-size:11px;padding:2px 8px;border-radius:999px;background:#fff4e5;color:#8a5a00}
.review-row textarea,.review-row select{font:inherit;padding:8px;border:1px solid #dce5ee;border-radius:8px;width:100%;box-sizing:border-box}
.review-actions{display:flex;flex-wrap:wrap;gap:8px}
</style>
