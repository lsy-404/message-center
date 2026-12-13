<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { FluentButton } from '@platform-kit/fluent/vue'
import { appPath } from './base'
import GroupSpace from './GroupSpace.vue'
import FilePreview from './FilePreview.vue'

type Entry = {
  id: string, name: string, sender: string, at: string, size: number | null,
  file: string | null, canFetch: boolean, state: string | null,
}
const props = defineProps<{
  api: <T>(path: string, options?: RequestInit) => Promise<T>
  conversation: string
  open: boolean
  nativeAvailable: boolean
}>()
const emit = defineEmits<{ close: [], locate: [id: string], native: [] }>()
const dialog = ref<HTMLDialogElement>()
const tab = ref<'files' | 'space'>('files')
const filesActive = computed(() => props.open && tab.value === 'files')
const openedSpace = ref(false)
function openSpace() { openedSpace.value = true; tab.value = 'space' }
const search = ref('')
const items = ref<Entry[]>([])
const next = ref<number | null>(null)
const loading = ref(false)
const error = ref('')
const preview = ref<Entry | null>(null)
const list = ref<HTMLElement | null>(null)
let savedScroll = 0
function openPreview(item: Entry) { savedScroll = list.value?.scrollTop || 0; preview.value = item }
async function closePreview() { preview.value = null; await nextTick(); if (list.value) list.value.scrollTop = savedScroll }
const url = (id: string) => appPath('/api/files/' + encodeURIComponent(id))
const pending = (item: Entry) => !item.file && ['pending', 'leased'].includes(item.state || '')
const waiting = computed(() => items.value.some(pending))
const date = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'short', day: 'numeric' })
const size = (n: number) => n < 1024 ? n + ' B' : n < 1048576 ? Math.ceil(n / 1024) + ' KB' : (n / 1048576).toFixed(1) + ' MB'
const previewable = (row: Entry) => row.file && /\.(txt|md|csv|json|log|srt|png|jpe?g|gif|webp|pdf)$/i.test(row.name)
let generation = 0
let timer: number | undefined
let poll: number | undefined
let closed = false

function schedule() {
  clearTimeout(poll)
  if (!closed && filesActive.value && waiting.value) poll = window.setTimeout(() => void load(0, true), 3000)
}
async function load(offset = 0, refresh = false) {
  const token = ++generation
  clearTimeout(poll)
  loading.value = !refresh
  if (!refresh) error.value = ''
  try {
    const path = '/api/conversations/' + encodeURIComponent(props.conversation) + '/files?'
    const pages: Entry[] = []
    let cursor: number | null = offset
    do {
      const params = new URLSearchParams({ q: search.value.trim(), offset: String(cursor) })
      const page: { items: Entry[], next: number | null } = await props.api(path + params)
      if (token !== generation) return
      pages.push(...page.items)
      cursor = page.next
    } while (refresh && cursor !== null && pages.length < items.value.length)
    items.value = offset ? [...items.value, ...pages] : pages
    next.value = cursor
    error.value = ''
    schedule()
  } catch {
    if (token === generation) error.value = '无法加载群文件，请重试。'
  } finally {
    if (token === generation) loading.value = false
  }
}

async function retrieve(row: Entry) {
  if (pending(row)) return
  row.state = 'pending'
  error.value = ''
  try {
    await props.api('/api/messages/' + encodeURIComponent(row.id) + '/fetch-media', { method: 'POST' })
    schedule()
  } catch {
    row.state = 'failed'
    error.value = '无法取回文件，请检查 QQ 连接或打开原生客户端。'
  }
}

watch([dialog, () => props.open], ([element, open]) => {
  if (open) element?.showModal()
  else {
    element?.close()
    preview.value = null
  }
}, { flush: 'post' })
watch(filesActive, (active) => {
  if (active) void load(0, items.value.length > 0)
  else {
    generation++
    clearTimeout(timer)
    clearTimeout(poll)
  }
}, { immediate: true })
watch(search, () => {
  generation++
  clearTimeout(timer)
  clearTimeout(poll)
  items.value = []
  next.value = null
  loading.value = true
  timer = window.setTimeout(() => void load(), 250)
}, { flush: 'sync' })
onUnmounted(() => { closed = true; generation++; clearTimeout(timer); clearTimeout(poll) })
</script>

<template>
  <dialog ref="dialog" aria-label="群文件" @cancel.prevent="preview ? closePreview() : emit('close')">
    <header>
      <strong>{{ preview?.name || '群文件' }}</strong>
      <FluentButton tone="subtle" @click="preview ? closePreview() : emit('close')">{{ preview ? '返回' : '关闭' }}</FluentButton>
    </header>
    <nav v-if="!preview" aria-label="群文件视图">
      <button type="button" :aria-pressed="tab === 'files'" @click="tab = 'files'">聊天文件</button>
      <button type="button" :aria-pressed="tab === 'space'" @click="openSpace">群空间</button>
      <small v-if="tab === 'files'">读取群空间会打开 QQ，可能标为已读</small>
    </nav>
    <GroupSpace
      v-if="openedSpace" v-show="tab === 'space'" :active="open && tab === 'space'"
      :api="api" :conversation="conversation" :native-available="nativeAvailable" @native="emit('native')"
    />
    <FilePreview v-if="preview && preview.file" :id="preview.file" :name="preview.name" :size="preview.size" />
    <template v-if="tab === 'files'">
      <div v-show="!preview" class="tools">
        <input v-model="search" type="search" maxlength="160" placeholder="搜索文件名或发送人" aria-label="搜索文件名或发送人">
        <FluentButton @click="load()">刷新</FluentButton>
      </div>
      <div ref="list" v-show="!preview" class="rows" :aria-busy="loading">
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-else-if="!items.length">{{ loading ? '正在读取…' : '没有找到匹配的群文件' }}</p>
        <article v-for="item in items" :key="item.file || item.id">
          <button type="button" class="entry" title="定位原消息" @click="emit('locate', item.id)">
            <span>{{ item.name }}</span>
            <small>{{ item.sender }} · {{ date.format(new Date(item.at)) }}{{ item.size == null ? '' : ' · ' + size(item.size) }}</small>
          </button>
          <div class="buttons">
            <FluentButton v-if="previewable(item)" tone="subtle" @click="openPreview(item)">预览</FluentButton>
            <a v-if="item.file" :href="url(item.file)" :download="item.name">下载</a>
            <FluentButton v-else-if="item.canFetch" :disabled="pending(item)" @click="retrieve(item)">{{ pending(item) ? '取回中…' : item.state === 'failed' ? '重试取回' : '取回' }}</FluentButton>
            <small v-else>仅原生查看</small>
          </div>
          <small v-if="!item.file && item.state === 'failed'" class="failure">取回失败，文件可能已过期或不在当前聊天窗口。</small>
        </article>
        <FluentButton v-if="next !== null" :busy="loading" @click="load(next)">更多文件</FluentButton>
      </div>
      <footer v-show="!preview"><small>来自已同步的群消息。取回文件可能会打开 QQ 会话并标为已读。</small>
        <FluentButton v-if="nativeAvailable" @click="emit('native')">打开原生 QQ</FluentButton>
      </footer>
    </template>
  </dialog>
</template>

<style scoped>
dialog { width: min(660px, 94vw); max-height: 86dvh; border: 1px solid var(--stroke-divider); border-radius: 12px; background: var(--layer-default); color: var(--text-primary); padding: 0; box-shadow: 0 15px 60px rgb(0 0 0 / 20%); }
dialog[open] { display: flex; flex-direction: column; }
nav { display: flex; gap: 8px; padding: 12px 18px 8px; align-items: center; flex-wrap: wrap; }
nav small { flex: 1 1 145px; }
nav button { padding: 7px 14px; border: 1px solid var(--stroke-divider); border-radius: 6px; background: var(--fluent-control); color: inherit; cursor: pointer; }
nav button[aria-pressed='true'] { color: var(--accent-soft-text); border-color: var(--accent-base); background: var(--accent-soft); font-weight: 600; }
dialog::backdrop { background: rgb(0 0 0 / 32%); }
header, .tools, article, footer, .buttons { display: flex; gap: 10px; align-items: center; justify-content: space-between; }
header, footer, .tools { padding: 14px 18px; }
header { font-size: 18px; padding-bottom: 0; }
strong, .entry span, .entry small { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; display: block; }
input { flex: 1; min-width: 0; color: inherit; background: var(--fluent-control); border: 1px solid var(--stroke-divider); padding: 7px 10px; border-radius: 5px; }
.rows, pre { overflow: auto; padding: 0 18px 12px; min-height: 100px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; }
article { padding: 12px 0; border-top: 1px solid var(--stroke-divider); flex-wrap: wrap; }
.entry { flex: 1; text-align: start; min-width: 100px; padding: 0; color: inherit; border: 0; background: transparent; cursor: pointer; }
.entry:hover span, a { color: var(--accent-soft-text); text-decoration: underline; }
small, p { font-size: 12px; color: var(--text-secondary); }
small { margin-top: 4px; }
.failure { flex-basis: 100%; }
footer { border-top: 1px solid var(--stroke-divider); }
footer small { flex: 1; }
</style>
