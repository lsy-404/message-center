<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { FluentButton } from '@platform-kit/fluent/vue'
import { appPath } from './base'
import AppIcon from './AppIcon.vue'
import FilePreview from './FilePreview.vue'

type Entry = { name: string, folder: boolean, detail: string, at: string, sender: string, downloads?: string, canDownload: boolean }
type Row = { item: Entry, cursor: string | null, key: string, file?: FileResult['file'] }
type Page = { ok: true, items: Entry[], total: string, quota: string, next: string | null }
type Directory = Pick<Page, 'total' | 'quota' | 'next'> & { rows: Row[], updated: string }
type FileResult = { ok: true, file: { id: string, name: string, size: number } }
const props = defineProps<{
  api: <T>(path: string, options?: RequestInit) => Promise<T>
  conversation: string
  active: boolean
  nativeAvailable: boolean
}>()
const emit = defineEmits<{ native: [] }>()
const directory = shallowRef<Directory>()
let root: Directory | undefined
let rootScroll = 0
const folder = ref('')
const search = ref('')
const query = ref('')
const busy = ref(false)
const error = ref('')
const preview = shallowRef<{ file: FileResult['file'], row: Row } | null>(null)
const space = ref<HTMLElement | null>(null)
const list = ref<HTMLElement | null>(null)
let activation = 0
let savedScroll = 0
let savedListScroll = 0
let generation = 0
const retry = ref<(() => void) | null>(null)
const messages: Record<string, string> = {
  group_space_busy: 'QQ 正忙，请稍后重试。',
  group_space_offline: 'QQ 未连接，请检查连接后重试。',
  group_space_timeout: '群空间读取超时，请重试。',
  group_space_changed: '群空间内容已变化，请刷新后重试。',
  group_space_unavailable: '无法打开群空间，请检查 QQ 状态。',
  media_too_large: '文件超过 50 MiB，无法取回。',
}
const message = (value: unknown) => messages[value instanceof Error ? value.message : String(value)] || '操作失败，请检查连接后重试。'
const path = () => '/api/conversations/' + encodeURIComponent(props.conversation) + '/group-space'
const location = () => folder.value ? { folder: folder.value } : query.value ? { q: query.value } : {}
const fileUrl = (id: string) => appPath('/api/files/' + encodeURIComponent(id))
const previewable = (item: Entry) => /\.(txt|md|csv|json|log|srt|png|jpe?g|gif|webp|pdf)$/i.test(item.name)
const rowKey = (item: Entry) => JSON.stringify([folder.value, query.value, item.folder, item.name, item.detail, item.at, item.sender])

async function load(cursor: string | null = null) {
  if (busy.value) return
  const token = ++generation
  const params = { ...location(), ...(cursor ? { cursor } : {}) }
  busy.value = true
  error.value = ''
  retry.value = () => { void load(cursor) }
  try {
    const page = await props.api<Page>(path(), { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(params) })
    if (token !== generation) return
    const merged = new Map((cursor && directory.value ? directory.value.rows : []).map((row) => [row.key, row]))
    for (const item of page.items) {
      const key = rowKey(item)
      if (!merged.has(key)) merged.set(key, { item, cursor, key })
    }
    directory.value = {
      rows: [...merged.values()], next: page.next, total: page.total, quota: page.quota,
      updated: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    }
    retry.value = null
  } catch (value) {
    if (token === generation) error.value = message(value)
  } finally {
    if (token === generation) busy.value = false
  }
}
function changeLocation(nextFolder: string, nextQuery: string) {
  if (busy.value) return
  if (!folder.value && !query.value) {
    root = directory.value
    rootScroll = list.value?.scrollTop || 0
  }
  folder.value = nextFolder
  query.value = nextQuery
  error.value = ''
  retry.value = null
  directory.value = !nextFolder && !nextQuery ? root : undefined
  if (directory.value) {
    root = undefined
    void nextTick(() => { if (list.value) list.value.scrollTop = rootScroll })
  } else void load()
}
function searchFiles() { changeLocation('', search.value.trim()) }
function clearSearch() { search.value = ''; changeLocation('', '') }

async function retrieve(row: Row, showPreview: boolean) {
  if (busy.value) return
  const token = ++generation
  const started = activation
  const params = { ...location(), ...(row.cursor ? { cursor: row.cursor } : {}), download: row.item }
  busy.value = true
  error.value = ''
  retry.value = () => { void retrieve(row, showPreview) }
  try {
    let file = row.file
    if (!file) {
      const result = await props.api<FileResult>(path(), { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(params) })
      if (token !== generation) return
      file = result.file
      row.file = file
    } else if (!showPreview) {
      const response = await fetch(fileUrl(file.id), { method: 'HEAD', cache: 'no-store', redirect: 'error' })
      if (token !== generation) return
      if (response.status === 404 || response.status === 410) {
        delete row.file
        throw new Error('file_expired')
      }
      if (!response.ok) throw new Error('file_unavailable')
    }
    retry.value = null
    if (started !== activation || !props.active) return
    if (showPreview) {
      savedScroll = space.value?.scrollTop || 0
      savedListScroll = list.value?.scrollTop || 0
      preview.value = { file, row }
    } else {
      const link = document.createElement('a')
      link.href = fileUrl(file.id)
      link.download = file.name
      link.click()
    }
  } catch (value) {
    if (token === generation) error.value = value instanceof Error && value.message === 'file_expired'
      ? '文件已过期，请重试取回。' : message(value)
  } finally {
    if (token === generation) busy.value = false
  }
}
async function closePreview() {
  preview.value = null
  await nextTick()
  if (space.value) space.value.scrollTop = savedScroll
  if (list.value) list.value.scrollTop = savedListScroll
}
function expirePreview() {
  if (preview.value) delete preview.value.row.file
}

watch(() => props.active, (active) => {
  if (active) return
  activation++
  if (preview.value) void closePreview()
})
onMounted(() => void load())
onUnmounted(() => { generation++ })
</script>

<template>
  <div ref="space" class="space">
    <template v-if="preview">
      <div class="toolbar"><strong>{{ preview.file.name }}</strong><FluentButton @click="closePreview">返回</FluentButton></div>
      <FilePreview :id="preview.file.id" :name="preview.file.name" :size="preview.file.size" @expired="expirePreview" />
    </template>
    <div v-show="!preview" class="listing">
      <p class="notice">读取群空间可能打开 QQ 会话并将其标为已读。文件取回上限为 50 MiB。</p>
      <div class="toolbar">
        <FluentButton v-if="folder || query" :disabled="busy" @click="clearSearch">返回根目录</FluentButton>
        <strong>{{ folder || (query ? `搜索：${query}` : '群空间') }}</strong>
        <FluentButton :disabled="busy" @click="load()">刷新</FluentButton>
      </div>
      <form class="search" @submit.prevent="searchFiles">
        <input v-model="search" maxlength="100" type="search" placeholder="搜索群空间文件" aria-label="搜索群空间文件">
        <FluentButton type="submit" :disabled="busy">搜索</FluentButton>
        <FluentButton :disabled="busy || (!search && !query)" @click="clearSearch">清除</FluentButton>
      </form>
      <div v-if="directory" class="summary">
        <span v-if="directory.total">{{ directory.total }} · </span><span v-if="directory.quota">{{ directory.quota }} · </span>
        已载入 {{ directory.rows.length }} 项 · {{ directory.updated }} 读取
      </div>
      <div ref="list" class="rows" :aria-busy="busy">
        <p v-if="error" role="alert">{{ error }} <FluentButton v-if="retry" :disabled="busy" @click="retry()">重试</FluentButton></p>
        <p v-if="!directory?.rows.length && !error">{{ busy ? '正在读取群空间…' : '暂无文件' }}</p>
        <article v-for="row in directory?.rows" :key="row.key">
          <button v-if="row.item.folder" class="entry folder" :disabled="busy || !!folder" @click="changeLocation(row.item.name, '')">
            <span>{{ row.item.name }} <AppIcon name="arrowRight" :size="14" /></span><small>文件夹 · {{ row.item.detail }}</small>
          </button>
          <div v-else class="entry">
            <span>{{ row.item.name }}</span>
            <small>{{ [row.item.detail, row.item.at, row.item.sender, row.item.downloads].filter(Boolean).join(' · ') }}</small>
          </div>
          <div v-if="!row.item.folder" class="buttons">
            <FluentButton v-if="row.item.canDownload && previewable(row.item)" :disabled="busy" @click="retrieve(row, true)">预览</FluentButton>
            <FluentButton v-if="row.item.canDownload" :disabled="busy" @click="retrieve(row, false)">下载</FluentButton>
            <small v-else>仅原生查看</small>
          </div>
        </article>
        <FluentButton v-if="directory?.next" :disabled="busy" @click="load(directory.next)">更多文件</FluentButton>
      </div>
      <footer><small v-if="busy">正在处理，请稍候…</small><FluentButton v-if="nativeAvailable" :disabled="busy" @click="emit('native')">打开原生 QQ</FluentButton></footer>
    </div>
  </div>
</template>

<style scoped>
.space { display: flex; flex-direction: column; min-height: 0; overflow: auto; }
.listing { display: flex; flex-direction: column; min-height: 0; }
.notice, .summary { margin: 0; padding: 8px 18px; font-size: 12px; color: var(--text-secondary); }
.notice { background: var(--fluent-control); }
.toolbar, .search, article, .buttons, footer { display: flex; gap: 10px; align-items: center; }
.toolbar, .search, footer { padding: 10px 18px; }
.toolbar strong { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
input { flex: 1; min-width: 0; color: inherit; background: var(--fluent-control); border: 1px solid var(--stroke-divider); padding: 7px 10px; border-radius: 5px; }
.rows { overflow: auto; padding: 0 18px 12px; min-height: 100px; }
article { justify-content: space-between; padding: 12px 0; border-top: 1px solid var(--stroke-divider); flex-wrap: wrap; }
.entry { flex: 1; min-width: 100px; overflow: hidden; }
.entry span, .entry small { display: block; overflow-wrap: anywhere; white-space: normal; }
.entry small { margin-top: 4px; }
.folder span { color: var(--accent-soft-text); }
.folder:hover span { text-decoration: underline; }
.folder svg { vertical-align: middle; }
.folder { text-align: start; padding: 0; color: inherit; border: 0; background: transparent; cursor: pointer; }
.folder:disabled { cursor: default; }
small, p { font-size: 12px; color: var(--text-secondary); }
footer { border-top: 1px solid var(--stroke-divider); justify-content: space-between; }
@container messages (max-width: 480px) { .search { flex-wrap: wrap; } .search input { flex-basis: 100%; } article { align-items: flex-start; } .buttons { flex-wrap: wrap; } }
</style>
