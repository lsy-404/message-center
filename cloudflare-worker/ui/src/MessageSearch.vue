<script setup lang="ts">
import { FluentButton, FluentField } from '@platform-kit/fluent/vue'
import { onMounted, onUnmounted, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import { formatListTime } from './presentation.mjs'

type SearchResult = {
  id: string
  conversationId: string
  conversationTitle: string
  channelLabel: string
  accountLabel: string
  senderName: string
  body: string
  occurredAt: string
}

const props = defineProps<{
  api: <T>(path: string, options?: RequestInit) => Promise<T>
  channel: 'chat' | 'sms'
  seed: string
  source?: { id: string, accountLabel: string, displayName: string }
  scope?: { id: string, title: string, contactId?: string }
}>()
const emit = defineEmits<{
  close: []
  locate: [conversation: string, message: string]
}>()

const dialog = ref<HTMLDialogElement | null>(null)
const input = ref(props.seed)
const results = ref<SearchResult[]>([])
const query = ref('')
const cursor = ref<string | null>(null)
const busy = ref(false)
const failed = ref(false)
let activeRequest: AbortController | undefined

async function search(more = false) {
  const q = more ? query.value : input.value.trim()
  if (!q || (more && !cursor.value)) return
  activeRequest?.abort()
  const request = new AbortController()
  activeRequest = request
  if (!more) {
    query.value = q
    results.value = []
    cursor.value = null
  }
  failed.value = false
  busy.value = true
  const params = new URLSearchParams({ q, channel: props.channel })
  if (props.source) params.set('connectorId', props.source.id)
  if (props.scope?.contactId) params.set('contactId', props.scope.contactId)
  else if (props.scope?.id) params.set('conversationId', props.scope.id)
  if (more && cursor.value) params.set('cursor', cursor.value)
  try {
    const page = await props.api<{ items: SearchResult[], nextCursor: string | null }>(
      '/api/messages/search?' + params, { signal: request.signal },
    )
    if (activeRequest !== request) return
    results.value = more ? [...results.value, ...page.items] : page.items
    cursor.value = page.nextCursor
  } catch {
    if (activeRequest === request && !request.signal.aborted) failed.value = true
  } finally {
    if (activeRequest === request) busy.value = false
  }
}

onMounted(() => {
  dialog.value?.showModal()
  dialog.value?.querySelector('input')?.focus()
  if (input.value.trim()) void search()
})
onUnmounted(() => activeRequest?.abort())
</script>

<template>
  <dialog ref="dialog" class="message-search-dialog" aria-labelledby="message-search-title" @close="emit('close')">
    <header class="message-search-header">
      <div>
        <h2 id="message-search-title">{{ scope ? '搜索当前会话' : source ? '搜索此线路' : channel === 'sms' ? '搜索全部短信' : '搜索全部聊天' }}</h2>
        <p v-if="scope || source">{{ [scope?.title, source?.accountLabel || source?.displayName].filter(Boolean).join(' · ') }}</p>
      </div>
      <FluentButton type="button" tone="subtle" aria-label="关闭搜索" @click="dialog?.close()"><AppIcon name="dismiss" :size="18" /></FluentButton>
    </header>
    <form class="message-search-form" role="search" @submit.prevent="search()">
      <FluentField v-model="input" label="消息关键词" type="search" placeholder="输入关键词" maxlength="200" />
      <FluentButton type="submit" tone="primary" :disabled="!input.trim()">搜索</FluentButton>
    </form>
    <div class="message-search-results" :aria-busy="busy">
      <p v-if="failed" role="status">搜索失败，请重试</p>
      <p v-else-if="busy && !results.length" role="status">正在搜索…</p>
      <p v-else-if="query && !results.length" role="status">没有找到匹配的消息</p>
      <ul v-if="results.length">
        <li v-for="result in results" :key="result.id">
          <button type="button" @click="emit('locate', result.conversationId, result.id)">
            <span class="message-search-meta">
              <strong>{{ result.conversationTitle }}</strong>
              <span>{{ result.channelLabel }}<template v-if="channel === 'sms' && result.accountLabel"> · {{ result.accountLabel }}</template><template v-if="result.senderName"> · {{ result.senderName }}</template></span>
              <time :datetime="result.occurredAt">{{ formatListTime(result.occurredAt) }}</time>
            </span>
            <span>{{ result.body }}</span>
          </button>
        </li>
      </ul>
      <FluentButton v-if="cursor" type="button" :disabled="busy" @click="search(true)">更多结果</FluentButton>
    </div>
  </dialog>
</template>

<style scoped>
.message-search-dialog {
  width: min(640px, calc(100% - 24px));
  max-height: min(80dvh, 680px);
  padding: 16px;
  border: 1px solid var(--stroke-surface-flyout);
  border-radius: 12px;
  color: var(--text-primary);
  background: var(--layer-default);
}
.message-search-dialog::backdrop { background: rgb(0 0 0 / 45%); }
.message-search-header, .message-search-form, .message-search-meta {
  display: flex;
  align-items: center;
  gap: 8px;
}
.message-search-header { justify-content: space-between; }
.message-search-header h2 { font-size: 18px; font-weight: 650; }
.message-search-header h2, .message-search-header p { margin: 0; }
.message-search-header p, .message-search-meta { color: var(--text-secondary); font-size: 12px; }
.message-search-form { margin: 14px 0; }
.message-search-form > :first-child { flex: 1; min-width: 0; }
.message-search-results ul { display: grid; gap: 4px; padding: 0; margin: 0 0 10px; list-style: none; }
.message-search-results li button {
  display: grid;
  width: 100%;
  gap: 4px;
  padding: 8px;
  border: 0;
  box-shadow: none;
  color: var(--text-primary);
  background: transparent;
  text-align: start;
  word-break: break-word;
}
.message-search-results li button:hover { background: var(--row-hover); }
.message-search-meta { flex-wrap: wrap; }
.message-search-meta time { margin-inline-start: auto; }
</style>
