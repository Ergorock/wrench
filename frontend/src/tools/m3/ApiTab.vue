<script setup lang="ts">
import { FileDown, FolderOpen, Play, Send } from '@lucide/vue'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { pushToast } from '../../shell/toasts'
import JobPanel from './JobPanel.vue'
import SessionBar from './SessionBar.vue'
import { countCsvRows, ipsServicePath } from './logic'
import type { ApiField, ApiResult } from './types'
import { useM3 } from './useM3'

const PREFIX = 'tools.m3.api.'
const { t } = useI18n()
const m3 = useM3()

const path = ref('/ips/service/')
const method = ref<'POST' | 'GET'>('POST')
const contentType = ref('application/xml')
const headers = ref('')
const body = ref('')
const fields = ref<ApiField[]>([])
const values = ref<Record<string, string>>({})
const result = ref<ApiResult | null>(null)
const sending = ref(false)
const csv = ref('')
const fileInput = ref<HTMLInputElement | null>(null)

const connected = computed(() => m3.state.value?.connected.api === true)
const busy = computed(() => m3.state.value?.job.running === true || sending.value)
const rowCount = computed(() => countCsvRows(csv.value))

/** Detects the variable fields of the pasted payload and keeps what was already typed. */
async function analyze(): Promise<void> {
  if (body.value.trim() === '') {
    fields.value = []
    return
  }
  try {
    fields.value = await m3.call<ApiField[]>('api_fields', { body: body.value })
  } catch {
    return // useTool has already shown the error toast.
  }
  values.value = Object.fromEntries(fields.value.map((f) => [f.key, values.value[f.key] ?? f.value]))
  const service = ipsServicePath(body.value)
  if (service !== null) path.value = service
}

/** The paste lands in the model after the event, so analyze on the next tick. */
function onPaste(): void {
  setTimeout(() => void analyze(), 0)
}

function common(): Record<string, unknown> {
  return {
    path: path.value,
    body: body.value,
    method: method.value,
    content_type: contentType.value,
    headers: headers.value,
  }
}

async function send(): Promise<void> {
  sending.value = true
  try {
    result.value = await m3.call<ApiResult>('api_call', { ...common(), values: values.value })
  } catch {
    // useTool has already shown the error toast; an expired session shows as disconnected.
  } finally {
    sending.value = false
  }
}

async function saveTemplate(): Promise<void> {
  try {
    const file = await m3.call<string>('save_csv', {
      name: 'api_template',
      header: fields.value.map((f) => f.key),
      rows: [fields.value.map((f) => values.value[f.key] ?? '')],
    })
    pushToast(t(`${PREFIX}templateSaved`, { path: file }), 'info')
  } catch {
    // useTool has already shown the error toast.
  }
}

async function loadFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) csv.value = await file.text()
  input.value = ''
}

async function runBulk(): Promise<void> {
  try {
    await m3.call('api_bulk', { ...common(), csv: csv.value })
  } catch {
    // useTool has already shown the error toast.
  }
}
</script>

<template>
  <div class="m3-panel">
    <SessionBar target="api" />

    <label class="m3-field">
      {{ t(`${PREFIX}body`) }}
      <textarea
        v-model="body"
        rows="10"
        spellcheck="false"
        :placeholder="t(`${PREFIX}bodyPlaceholder`)"
        @paste="onPaste"
        @change="analyze"
      />
    </label>

    <div class="m3-row">
      <label class="m3-field">
        {{ t(`${PREFIX}method`) }}
        <select v-model="method">
          <option>POST</option>
          <option>GET</option>
        </select>
      </label>
      <label class="m3-field path">
        {{ t(`${PREFIX}path`) }}
        <input v-model="path" type="text" spellcheck="false" />
      </label>
      <label class="m3-field type">
        {{ t(`${PREFIX}contentType`) }}
        <input v-model="contentType" type="text" spellcheck="false" />
      </label>
    </div>

    <label class="m3-field">
      {{ t(`${PREFIX}headers`) }}
      <textarea v-model="headers" rows="2" spellcheck="false" />
    </label>

    <p v-if="fields.length === 0" class="m3-muted">{{ t(`${PREFIX}noFields`) }}</p>
    <template v-else>
      <h3 class="title">{{ t(`${PREFIX}fields`, { count: fields.length }) }}</h3>
      <div class="fields">
        <label v-for="f in fields" :key="f.key" class="m3-field" :title="f.path">
          {{ f.key }}
          <input v-model="values[f.key]" type="text" spellcheck="false" :placeholder="f.hint" />
        </label>
      </div>
    </template>

    <div class="m3-row">
      <button type="button" class="primary" :disabled="busy || !connected || path.trim() === ''" @click="send">
        <Send :size="15" class="m3-icon" />
        {{ t(`${PREFIX}send`) }}
      </button>
      <button type="button" :disabled="fields.length === 0" @click="saveTemplate">
        <FileDown :size="15" class="m3-icon" />
        {{ t(`${PREFIX}template`) }}
      </button>
      <template v-if="result">
        <span class="m3-badge" :class="{ on: result.status < 400 }">
          {{ t(`${PREFIX}status`) }} {{ result.status }} {{ result.reason }}
        </span>
        <span class="m3-muted">{{ t(`${PREFIX}elapsed`, { ms: result.elapsed_ms }) }}</span>
      </template>
    </div>

    <label class="m3-field">
      {{ t(`${PREFIX}response`) }}
      <pre class="m3-log response">{{ result ? result.body : t(`${PREFIX}empty`) }}</pre>
    </label>

    <h3 class="title">{{ t(`${PREFIX}bulk`) }}</h3>
    <p class="m3-muted">{{ t(`${PREFIX}bulkHelp`, { dir: m3.config.value.output_dir }) }}</p>
    <textarea v-model="csv" rows="5" spellcheck="false" :placeholder="t(`${PREFIX}csvPlaceholder`)" />
    <div class="m3-row">
      <button type="button" @click="fileInput?.click()">
        <FolderOpen :size="15" class="m3-icon" />
        {{ t(`${PREFIX}loadFile`) }}
      </button>
      <input ref="fileInput" type="file" accept=".csv,.txt" hidden @change="loadFile" />
      <button
        type="button"
        class="primary"
        :disabled="busy || !connected || path.trim() === '' || rowCount === 0"
        @click="runBulk"
      >
        <Play :size="15" class="m3-icon" />
        {{ t(`${PREFIX}runBulk`, { count: rowCount }) }}
      </button>
    </div>
    <JobPanel :kinds="['api_bulk']" />
  </div>
</template>

<style scoped>
.path {
  flex: 1;
  min-width: 220px;
}

.type {
  width: 180px;
}

.path input,
.type input {
  width: 100%;
}

.title {
  margin: 4px 0 0;
  font-size: 14px;
}

.fields {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 10px;
}

.fields input {
  width: 100%;
}

.response {
  max-height: 420px;
  user-select: text;
}
</style>
