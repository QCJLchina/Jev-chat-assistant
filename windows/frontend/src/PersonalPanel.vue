<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { checked, errorMessage, m, t } from './i18n'
import type { Message } from './i18n'
import { blankContact, bridge } from './types'
import type { Contact, Profile } from './types'

const props = defineProps<{ disabled: boolean; profile?: Profile; background: string; limit: number }>()
const contact = defineModel<Contact>('contact', { required: true })
const mask = defineModel<boolean>('mask', { required: true })
const terms = defineModel<string>('terms', { required: true })
const imitate = defineModel<boolean>('imitate', { required: true })
const summarize = defineModel<boolean>('summarize', { required: true })
const emit = defineEmits<{ select: [value: Contact]; notify: [value: Message, error: boolean]; append: [text: string] }>()
const rows = ref<Contact[]>([])
const pending = ref(false)
const loadingBook = ref(false)
const form = ref<HTMLFieldSetElement>()
let disposed = false
const image = ref('')
const description = ref('')
const described = ref(false)
const file = ref<HTMLInputElement>()
let epoch = 0
onBeforeUnmount(() => { disposed = true; epoch++ })
function clearImage() {
  epoch++
  described.value = false
  image.value = description.value = ''
  if (file.value) file.value.value = ''
}
watch(() => [mask.value, props.profile?.id], clearImage)

async function book(action: 'list' | 'save' | 'delete') {
  const api = bridge()
  if (!api?.contact_book || pending.value || loadingBook.value) return
  if (action === 'delete' && !window.confirm(t('personal.remove'))) return
  // Loading the dropdown must not disable a field while the user is typing.
  const busy = action === 'list' ? loadingBook : pending
  const record = { ...contact.value }
  if (action === 'save' && form.value) {
    // Include the final visible value even if IME composition just ended.
    for (const key of ['name', 'relationship', 'notes', 'tone'] as const) {
      const field = form.value.querySelector<HTMLInputElement | HTMLTextAreaElement>('[name="' + key + '"]')
      if (field) record[key] = field.value
    }
  }
  busy.value = true
  try {
    const result = checked(await api.contact_book(action, action === 'list' ? {} : record))
    if (disposed) return
    rows.value = result.contacts
    if (action === 'save') {
      contact.value = { ...rows.value.find(row => row.id === result.id)! }
      emit('notify', m('personal.saved'), false)
    }
    if (action === 'delete') emit('select', blankContact())
  } catch (e) { emit('notify', errorMessage(e), true) }
  finally { busy.value = false }
}
function select(event: Event) {
  const el = event.target as HTMLSelectElement
  const next = rows.value.find(row => row.id === el.value) ?? blankContact()
  el.value = contact.value.id
  if (window.confirm(t('personal.switch'))) emit('select', { ...next })
}
function pick() {
  const selected = file.value?.files?.[0]
  clearImage()
  if (!selected) return
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(selected.type) || selected.size > 5 * 1024 * 1024) {
    emit('notify', m('personal.badImage'), true)
    return
  }
  const reader = new FileReader()
  const token = epoch
  reader.onload = () => { if (token === epoch) image.value = String(reader.result) }
  reader.onerror = () => emit('notify', m('personal.badImage'), true)
  reader.readAsDataURL(selected)
}
async function describe() {
  const api = bridge()
  const profile = props.profile
  if (!api || !profile || mask.value || !image.value || pending.value) return
  if (!window.confirm(t('personal.imageWarning') + '\n' + profile.model + ' · ' + profile.base_url)) return
  const token = epoch
  pending.value = true
  try {
    const result = checked(await api.describe_image({ id: profile.id, model: profile.model,
      base_url: profile.base_url, data: image.value.split(',')[1], confirmed: true, mask: mask.value }))
    if (token === epoch) { description.value = result.text; described.value = true }
  } catch (e) { if (token === epoch) emit('notify', errorMessage(e), true) }
  finally { pending.value = false }
}
function append() {
  const text = [props.background, description.value.trim()].filter(Boolean).join('\n')
  if (Array.from(text).length > props.limit) return emit('notify', m('context.tooLong', {limit: props.limit}), true)
  emit('append', text)
  clearImage()
}
</script>

<template>
  <details class="surface personal-panel" @toggle="($event.target as HTMLDetailsElement).open && book('list')">
    <summary>{{ t('personal.title') }} · {{ contact.name || t('personal.none') }}
      <span v-if="mask">{{ t('personal.mask') }}</span>
      <span v-if="imitate">{{ t('personal.imitate') }}</span>
      <span v-if="summarize">{{ t('personal.summary') }}</span>
    </summary>
    <fieldset ref="form" :disabled="disabled || pending">
      <label>{{ t('personal.contact') }}
        <select id="contact-select" :disabled="loadingBook" :value="contact.id" @change="select">
          <option value="">{{ t('personal.none') }}</option>
          <option v-for="item in rows" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select>
      </label>
      <div class="contact-fields">
        <label>{{ t('personal.name') }}<input id="contact-name" name="name" v-model="contact.name" maxlength="60" /></label>
        <label>{{ t('settings.relationship') }}<input id="contact-relation" name="relationship" v-model="contact.relationship" maxlength="200" /></label>
        <label>{{ t('personal.notes') }}<textarea id="contact-notes" name="notes" v-model="contact.notes" maxlength="2000" rows="3" /></label>
        <label>{{ t('personal.tone') }}<textarea id="contact-tone" name="tone" v-model="contact.tone" maxlength="400" rows="3" /></label>
      </div>
      <p class="field-hint">{{ t('personal.local') }}</p>
      <div class="reply-actions">
        <button class="button button-outline" id="contact-save" :disabled="loadingBook || !contact.name.trim()" @click="book('save')">{{ t('common.save') }}</button>
        <button v-if="contact.id" class="button button-outline" id="contact-delete" :disabled="loadingBook" @click="book('delete')">{{ t('common.delete') }}</button>
      </div>
      <div class="personal-options">
        <label><input id="imitate" type="checkbox" v-model="imitate" />{{ t('personal.imitate') }}</label>
        <label><input id="summarize" type="checkbox" v-model="summarize" />{{ t('personal.summary') }}</label>
        <label><input id="mask" type="checkbox" v-model="mask" />{{ t('personal.mask') }}</label>
      </div>
      <p v-if="imitate || summarize" class="field-hint">{{ t('personal.extract') }}</p>
      <label v-if="mask">{{ t('personal.maskHint') }}<textarea id="mask-terms" v-model="terms" maxlength="500" rows="2" /></label>
      <div v-else class="vision">
        <label>{{ t('personal.image') }}<input ref="file" id="vision-file" type="file" accept="image/jpeg,image/png,image/webp" @change="pick" /></label>
        <template v-if="image">
          <img :src="image" :alt="t('personal.image')" />
          <p class="field-hint">{{ t('personal.imageWarning') }} {{ profile?.model || t('error.profileMissing') }}</p>
          <div class="reply-actions">
            <button id="vision-send" class="button button-outline" :disabled="!profile" @click="describe">{{ t('personal.recognize') }}</button>
            <button class="button button-quiet" @click="clearImage">{{ t('common.cancel') }}</button>
          </div>
          <template v-if="description || described">
            <textarea v-model="description" id="vision-text" rows="3" :aria-label="t('personal.image')" />
            <button id="vision-add" class="button button-outline" :disabled="!description.trim()" @click="append">{{ t('personal.append') }}</button>
          </template>
        </template>
      </div>
    </fieldset>
  </details>
</template>

<style scoped>
.personal-panel{padding:15px 18px;margin:12px 0;color:#36546e;font-size:13px;overflow-wrap:anywhere}
summary{font-weight:650;cursor:pointer}
summary span{display:inline-block;margin-left:8px;padding:3px 8px;border-radius:8px;background:#e3f5ee;color:#206348;font-size:11px}
fieldset{min-width:0;border:0;margin:12px 0 0;padding:0;display:grid;gap:10px}
.contact-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:12px}
label{display:grid;gap:6px;min-width:0;font-size:12px}
input:not([type=checkbox]),textarea,select{padding:8px;width:100%;min-width:0;border:1px solid #d7e2ec;border-radius:8px;font:inherit;color:#234561;background:white}
.personal-options{display:flex;gap:15px;flex-wrap:wrap;border-top:1px solid #e4edf3;padding-top:14px}
.personal-options label{display:flex;align-items:center}
.vision{display:grid;gap:8px;min-width:0}
.vision img{max-height:210px;max-width:100%;object-fit:contain}
</style>
