<script setup lang="ts">
import { FluentButton, FluentField } from '@platform-kit/fluent/vue'
import {
  MailComposer,
  MailIcon,
  MailWorkspace,
  composeSeed,
  provideMailLocale,
  provideMailMessages,
  zhCN,
  type ComposeDraft,
  type ComposeMode,
  type DraftOrigin,
  type MailAction,
  type MailContactAction,
  type Mailbox,
  type MailFolder,
  type MailIconName,
  type MailMessage,
  type MailSummary,
  type MailUndoEvent,
} from '@platform-kit/mail'
import { computed, ref, watch } from 'vue'
import { accountAddresses, type Api, type MailAccounts } from './accounts'
import { mailErrorText } from './errors'
import { createMailSource, type MailReplyTarget } from './source'

type MailConversation = { id: string, unreadCount: number, lastMessageAt?: string | null }

const props = defineProps<{
  api: Api
  accounts: MailAccounts
  conversations: readonly MailConversation[]
}>()

const emit = defineEmits<{
  notify: [text: string]
  changed: []
}>()

provideMailMessages(() => zhCN)
provideMailLocale('zh-CN')

const EMAIL_ROUTING_CONNECTOR = 'email-routing'
const FOLDER_ICONS: Record<string, MailIconName> = { inbox: 'inbox', sent: 'sent', drafts: 'drafts', junk: 'junk' }
const FOLDER_ACTIONS: Record<string, MailAction[]> = { inbox: ['read'], sent: [], drafts: ['deleteForever'], junk: ['notJunk'] }

const mail = createMailSource(props.api, () => props.accounts.accounts.value)
const folderId = ref('inbox')
const searchText = ref('')
const query = ref('')
const activeId = ref<string | null>(null)
const workspace = ref<InstanceType<typeof MailWorkspace> | null>(null)
const searchForm = ref<HTMLFormElement | null>(null)

const unread = computed(() => props.conversations.reduce((total, item) => total + item.unreadCount, 0))
const folders = computed<MailFolder[]>(() => [
  { id: 'inbox', role: 'inbox', label: '收件箱', unread: unread.value },
  { id: 'sent', role: 'sent', label: '已发送' },
  { id: 'drafts', role: 'drafts', label: '草稿' },
  { id: 'junk', role: 'junk', label: '已过滤', moveTarget: false },
])
const target = computed(() => ({ folder: folderId.value, q: query.value, scope: 'folder' as const }))
const activity = computed(() => props.conversations.map((item) => `${item.id}:${item.lastMessageAt ?? ''}:${item.unreadCount}`).join('|'))

watch(activity, () => { void workspace.value?.refresh() })
watch(searchText, (value) => { if (!value.trim()) query.value = '' })

type Session = {
  key: number
  origin: DraftOrigin
  initial: ComposeDraft
  draftId: string | null
  fromOptions: string[]
  sendBlocked: string
}
const session = ref<Session | null>(null)
let sessionKey = 0

function sendersFor(reply: MailReplyTarget | null) {
  const accounts = props.accounts.sendable.value
  if (!reply) return [...new Set(accounts.flatMap(accountAddresses))]
  if (reply.connectorId === EMAIL_ROUTING_CONNECTOR) return reply.deliveredTo ? [reply.deliveredTo] : []
  const account = accounts.find((item) => item.id === reply.connectorId)
  return account ? accountAddresses(account) : []
}

function begin(origin: DraftOrigin, draftId: string | null = null, to: Mailbox[] = []) {
  const reply = draftId ? mail.draftReplyTarget(draftId) : origin.mode === 'reply' && origin.source ? mail.replyTarget(origin.source) : null
  const fromOptions = sendersFor(reply)
  const initial = composeSeed(origin, { addresses: fromOptions, messages: zhCN, locale: 'zh-CN' })
  if (origin.mode === 'reply' && reply?.replyTo) initial.to = [{ name: '', address: reply.replyTo }]
  if (to.length) initial.to = to
  const sendBlocked = fromOptions.length ? ''
    : reply ? '收到这封邮件的邮箱已断开或需要重新授权，暂时不能回复'
      : '先在接入管理中连接 Gmail 或 Outlook，才能写新邮件'
  session.value = { key: ++sessionKey, origin, initial, draftId, fromOptions, sendBlocked }
}

function compose(mode: ComposeMode, message: MailMessage | null) {
  // Each mail goes to one recipient, so reply all answers the sender like reply.
  begin({ mode: mode === 'replyAll' ? 'reply' : mode, source: message })
}

async function openDraft(summary: MailSummary) {
  try {
    begin({ mode: 'draft', source: await mail.source.read(summary.id) }, summary.id)
  } catch (error) {
    emit('notify', mailErrorText(error))
  }
}

function finish() {
  session.value = null
  void workspace.value?.refresh()
}

function sent() {
  emit('notify', '邮件已发送')
  emit('changed')
  finish()
}

function go(id: string) {
  folderId.value = id
  activeId.value = null
}

function goRole(role: string) {
  if (folders.value.some((folder) => folder.id === role)) go(role)
}

function search() {
  query.value = searchText.value.trim()
  activeId.value = null
}

function focusSearch() {
  searchForm.value?.querySelector('input')?.focus()
}

async function contact(action: MailContactAction, mailbox: Mailbox) {
  if (action === 'compose') {
    begin({ mode: 'new', source: null }, null, [mailbox])
  } else if (action === 'search') {
    searchText.value = mailbox.address
    search()
  } else {
    try {
      await navigator.clipboard.writeText(mailbox.address)
      emit('notify', '地址已复制')
    } catch {
      emit('notify', '无法写入剪贴板')
    }
  }
}

function undoable(event: MailUndoEvent) {
  emit('notify', event.message)
  emit('changed')
}
</script>

<template>
  <div class="mail-view">
    <aside class="mail-nav" aria-label="邮件文件夹">
      <FluentButton class="mail-compose" tone="primary" type="button" @click="begin({ mode: 'new', source: null })">
        <MailIcon name="compose" :size="18" />写邮件
      </FluentButton>
      <nav class="mail-folders">
        <button
          v-for="folder in folders"
          :key="folder.id"
          type="button"
          class="mail-folder"
          :class="{ active: folder.id === folderId }"
          :aria-current="folder.id === folderId ? 'page' : undefined"
          @click="go(folder.id)"
        >
          <MailIcon :name="FOLDER_ICONS[folder.id]" :size="18" />
          <span class="mail-folder-label">{{ folder.label }}</span>
          <span v-if="folder.unread" class="mail-folder-count">{{ folder.unread > 99 ? '99+' : folder.unread }}</span>
          <span v-if="folder.unread" class="sr-only">，{{ folder.unread }} 封未读</span>
        </button>
      </nav>
    </aside>
    <section class="mail-main" aria-label="邮件">
      <form ref="searchForm" class="mail-search" role="search" @submit.prevent="search">
        <FluentField v-model="searchText" label="搜索邮件" type="search" placeholder="搜索发件人、收件地址、主题或正文" />
      </form>
      <div class="mail-workspace">
        <MailWorkspace
          ref="workspace"
          :source="mail.source"
          :folders="folders"
          :target="target"
          :active-id="activeId"
          :conversations="false"
          :actions-for="(folder) => FOLDER_ACTIONS[folder?.id ?? ''] ?? []"
          :more-actions-for="() => []"
          :describe-error="mailErrorText"
          @open="(id) => (activeId = id)"
          @go="goRole"
          @compose="compose"
          @open-draft="openDraft"
          @search="focusSearch"
          @contact="contact"
          @undoable="undoable"
          @error="(error) => emit('notify', mailErrorText(error))"
          @changed="emit('changed')"
        />
      </div>
    </section>
    <MailComposer
      v-if="session"
      :key="session.key"
      :source="mail.source"
      :origin="session.origin"
      :initial="session.initial"
      :draft-id="session.draftId"
      :from-options="session.fromOptions"
      :hide-copies="true"
      :schedule="false"
      :limits="{ recipients: 1 }"
      :send-blocked="session.sendBlocked"
      :describe-error="mailErrorText"
      @close="finish"
      @discarded="finish"
      @sent="sent"
    />
  </div>
</template>

<style scoped>
.mail-view {
  display: flex;
  min-width: 0;
  min-height: 0;
  background: var(--fluent-surface);
}
.mail-nav {
  display: flex;
  flex: 0 0 200px;
  flex-direction: column;
  gap: 12px;
  padding: 12px 8px;
  border-right: 1px solid var(--fluent-border);
}
.mail-compose { justify-content: center; gap: 6px; }
.mail-folders { display: flex; flex-direction: column; gap: 2px; }
.mail-folder {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 36px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--fluent-radius, 6px);
  background: transparent;
  color: var(--fluent-text);
  cursor: pointer;
  text-align: left;
}
.mail-folder:hover { background: var(--fluent-control-hover); }
.mail-folder.active { background: var(--fluent-selection); font-weight: 600; }
.mail-folder-label { flex: 1; min-width: 0; }
.mail-folder-count { color: var(--fluent-accent-link, var(--fluent-accent)); font-size: 12px; font-weight: 600; }
.mail-main {
  display: flex;
  flex: 1;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
}
.mail-search { padding: 10px 12px; border-bottom: 1px solid var(--fluent-border); }
.mail-workspace { flex: 1; min-height: 0; }

@media (max-width: 820px) {
  .mail-view { flex-direction: column; }
  .mail-nav {
    flex: 0 0 auto;
    flex-direction: row;
    align-items: center;
    gap: 8px;
    padding: 8px;
    overflow-x: auto;
    border-right: 0;
    border-bottom: 1px solid var(--fluent-border);
  }
  .mail-compose { flex: 0 0 auto; }
  .mail-folders { flex-direction: row; }
  .mail-folder { flex: 0 0 auto; }
}
</style>
