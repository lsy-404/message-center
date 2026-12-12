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
  type MailDataSource,
  type Mailbox,
  type MailFolder,
  type MailIconName,
  type MailMessage,
  type MailSummary,
  type MailUndoEvent,
} from '@platform-kit/mail'
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { appPath } from '../base'
import { accountAddresses, type Api, type MailAccounts } from './accounts'
import { mailErrorText } from './errors'
import { CONTACT_FOLDER_PREFIX, createMailSource, type MailReplyTarget } from './source'

type MailConversation = { id: string, unreadCount: number, lastMessageAt?: string | null }
type Channel = { id: string, view: 'chat' | 'sms' | 'mail', label: string, account: string, title: string }
type Contact = { id: string, name: string, conversationIds: string[], channels: Channel[] }

const props = defineProps<{
  api: Api
  accounts: MailAccounts
  conversations: readonly MailConversation[]
  standalone: boolean
  visible: boolean
  route: { conversationId: string, messageId: string, query: string }
  contacts: readonly Contact[]
  linkContact: (conversationId: string, contactId: string, name: string) => Promise<void>
}>()

const emit = defineEmits<{
  notify: [text: string]
  notifications: []
  changed: []
  openConversation: [id: string, view: Channel['view']]
}>()

provideMailMessages(() => zhCN)
provideMailLocale('zh-CN')

const EMAIL_ROUTING_CONNECTOR = 'email-routing'
const FOLDER_ICONS: Record<string, MailIconName> = {
  inbox: 'inbox', starred: 'star', sent: 'sent', drafts: 'drafts', archive: 'archive', junk: 'junk', trash: 'trash',
}
const FOLDER_ACTIONS: Record<string, MailAction[]> = {
  inbox: ['archive', 'delete', 'read', 'unread', 'star', 'unstar'],
  starred: ['read', 'unread', 'unstar'],
  sent: ['archive', 'delete', 'star', 'unstar'],
  drafts: ['deleteForever'],
  archive: ['restore', 'delete', 'read', 'unread', 'star', 'unstar'],
  junk: ['notJunk', 'archive', 'delete', 'star', 'unstar'],
  trash: ['restore'],
}

const mail = createMailSource(props.api, () => props.accounts.accounts.value)

type Translation = { subject: string | null, html: string | null, text: string | null }
const translations = new Map<string, Translation>()
const translated = reactive(new Set<string>())
const translating = ref<string | null>(null)
const REGION_KEY = 'message-center.mail-image-region'
const storedRegion = ref(localStorage.getItem(REGION_KEY) ?? '')
const imageRegions = computed(() => props.accounts.settings.value.imageRegions)
const imageRegion = computed(() => {
  const regions = imageRegions.value
  return [storedRegion.value, props.accounts.settings.value.imageRegion].find((value) => regions.some((item) => item.value === value)) ?? 'auto'
})

function chooseImageRegion(value: string) {
  storedRegion.value = value
  localStorage.setItem(REGION_KEY, value)
}

// The loader URL is the only remote address that takes a region; other addresses load as they are.
function remoteImageUrl(url: string, region: string) {
  try {
    const target = new URL(url)
    if (target.origin !== location.origin || !target.pathname.endsWith('/api/mail/loader') || region === 'auto') return url
    target.searchParams.set('r', region)
    return target.href
  } catch {
    return url
  }
}

const source: MailDataSource = {
  ...mail.source,
  async read(id) {
    const message = await mail.source.read(id)
    const result = translated.has(id) ? translations.get(id) : undefined
    if (!result) return message
    return {
      ...message,
      subject: result.subject ?? message.subject,
      html: result.html ?? message.html,
      text: result.text ?? message.text,
    }
  },
}
const contactFolder = ref('')
const folderId = ref('inbox')
const searchText = ref('')
const query = ref('')
const activeId = ref<string | null>(null)
const linkMessageId = ref('')
const contactTarget = ref('new')
const contactName = ref('')
const linkingContact = ref(false)
const workspace = ref<InstanceType<typeof MailWorkspace> | null>(null)
const searchForm = ref<HTMLFormElement | null>(null)

const unread = computed(() => props.conversations.reduce((total, item) => total + item.unreadCount, 0))
const linkedFolderName = computed(() => {
  const contact = props.contacts.find((item) => item.conversationIds.includes(contactFolder.value))
  return contact?.name ?? props.contacts.flatMap((item) => item.channels).find((item) => item.id === contactFolder.value)?.title ?? '关联邮件'
})
const folders = computed<MailFolder[]>(() => [
  ...(contactFolder.value ? [{ id: CONTACT_FOLDER_PREFIX + contactFolder.value, role: 'custom' as const, label: linkedFolderName.value, moveTarget: false }] : []),
  { id: 'inbox', role: 'inbox', label: '收件箱', unread: unread.value },
  { id: 'starred', role: 'custom', label: '已加星标', moveTarget: false },
  { id: 'sent', role: 'sent', label: '已发送', moveTarget: true },
  { id: 'drafts', role: 'drafts', label: '草稿' },
  { id: 'archive', role: 'archive', label: '归档' },
  { id: 'junk', role: 'junk', label: '已过滤', moveTarget: false },
  { id: 'trash', role: 'trash', label: '已删除' },
])
const target = computed(() => ({ folder: folderId.value, q: query.value, scope: 'folder' as const }))
const activity = computed(() => props.conversations.map((item) => `${item.id}:${item.lastMessageAt ?? ''}:${item.unreadCount}`).join('|'))

watch(activity, () => { if (props.visible) void workspace.value?.refresh() })
watch(() => props.visible, (visible) => { if (visible) void workspace.value?.refresh() })
watch(searchText, (value) => { if (!value.trim()) query.value = '' })
watch(() => props.route, (route) => {
  contactFolder.value = route.conversationId
  folderId.value = contactFolder.value ? CONTACT_FOLDER_PREFIX + contactFolder.value : 'inbox'
  searchText.value = route.query
  query.value = route.query.trim()
  openMessage(route.messageId || null)
}, { immediate: true })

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

async function compose(mode: ComposeMode, message: MailMessage | null) {
  // Replies and forwards quote the original text, not the translation on screen.
  const original = message && translated.has(message.id) ? await mail.source.read(message.id).catch(() => message) : message
  // Each mail goes to one recipient, so reply all answers the sender like reply.
  begin({ mode: mode === 'replyAll' ? 'reply' : mode, source: original })
}

async function toggleTranslation(message: MailMessage) {
  const id = message.id
  if (translating.value) return
  if (translated.has(id)) {
    translated.delete(id)
  } else {
    if (!translations.has(id)) {
      translating.value = id
      try {
        const result = await props.api<{ skipped: boolean } & Translation>(`/api/mail/messages/${encodeURIComponent(id)}/translate`, {
          method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}',
        })
        if (result.skipped) {
          emit('notify', '这封邮件已经是中文')
          return
        }
        translations.set(id, result)
      } catch (error) {
        emit('notify', mailErrorText(error))
        return
      } finally {
        translating.value = null
      }
    }
    translated.add(id)
  }
  if (activeId.value === id) {
    // The kit reads the open mail again only when its id changes.
    activeId.value = null
    await nextTick()
    activeId.value = id
  }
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

function openMessage(id: string | null) {
  if (id !== activeId.value) linkMessageId.value = ''
  activeId.value = id
  if (!props.standalone) return
  const url = new URL(location.href)
  for (const [key, value] of Object.entries({ mailMessage: id, conversation: contactFolder.value, q: query.value })) {
    if (value) url.searchParams.set(key, value)
    else url.searchParams.delete(key)
  }
  window.history.replaceState(window.history.state, '', url)
}

function go(id: string) {
  if (!id.startsWith(CONTACT_FOLDER_PREFIX)) contactFolder.value = ''
  folderId.value = id
  openMessage(null)
}

function goRole(role: string) {
  if (folders.value.some((folder) => folder.id === role)) go(role)
}

function search() {
  query.value = searchText.value.trim()
  openMessage(null)
}

const standaloneHref = computed(() => {
  const url = new URL(appPath('/mail'), location.origin)
  if (activeId.value) url.searchParams.set('mailMessage', activeId.value)
  if (contactFolder.value) url.searchParams.set('conversation', contactFolder.value)
  if (query.value) url.searchParams.set('q', query.value)
  return url.href
})

function linkedContact(messageId: string) {
  const ids = mail.identity(messageId)?.conversationIds
  return ids && props.contacts.find((item) => item.conversationIds.some((id) => ids.includes(id)))
}

function beginContactLink(message: MailMessage) {
  if (linkMessageId.value === message.id) {
    linkMessageId.value = ''
    return
  }
  const from = message.folder === 'sent' ? message.to[0] : message.from
  contactTarget.value = 'new'
  contactName.value = from?.name || mail.identity(message.id)?.address || ''
  linkMessageId.value = message.id
}

async function saveContactLink(messageId: string) {
  const conversationId = mail.identity(messageId)?.conversationIds[0]
  if (!conversationId || linkingContact.value) return
  linkingContact.value = true
  try {
    await props.linkContact(conversationId, contactTarget.value, contactName.value)
    linkMessageId.value = ''
    emit('notify', '已关联联系人')
  } catch (error) {
    emit('notify', error instanceof Error ? error.message : String(error))
  } finally {
    linkingContact.value = false
  }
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
      <a v-if="!standalone" :href="standaloneHref" target="_blank" rel="noopener" class="mail-folder">
        打开邮箱应用
      </a>
      <button type="button" class="mail-folder" @click="emit('notifications')">
        通知
      </button>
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
          <MailIcon :name="FOLDER_ICONS[folder.id] || 'inbox'" :size="18" />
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
          :source="source"
          :folders="folders"
          :target="target"
          :active-id="activeId"
          :shortcuts="visible"
          :conversations="false"
          :actions-for="(folder) => FOLDER_ACTIONS[folder?.id ?? ''] ?? []"
          :more-actions-for="() => []"
          :describe-error="mailErrorText"
          :image-regions="imageRegions"
          :image-region="imageRegion"
          :remote-image-url="remoteImageUrl"
          :remote-images="(message: MailMessage) => mail.imagesShown(message.id)"
          @update:image-region="chooseImageRegion"
          @open="openMessage"
          @go="goRole"
          @compose="compose"
          @open-draft="openDraft"
          @search="focusSearch"
          @contact="contact"
          @undoable="undoable"
          @error="(error) => emit('notify', mailErrorText(error))"
          @changed="emit('changed')"
        >
          <template #readerToolbar="{ message }">
            <details v-if="linkedContact(message.id)" class="mail-contact">
              <summary>{{ linkedContact(message.id)?.name }}</summary>
              <div class="mail-contact-menu">
                <strong>关联会话</strong>
                <button
                  v-for="channel in linkedContact(message.id)?.channels"
                  :key="channel.id"
                  type="button"
                  @click="emit('openConversation', channel.id, channel.view)"
                >{{ channel.label }}<span v-if="channel.account"> · {{ channel.account }}</span></button>
              </div>
            </details>
            <div v-else-if="mail.identity(message.id)" class="mail-contact">
              <FluentButton type="button" tone="subtle" :aria-expanded="linkMessageId === message.id" @click="beginContactLink(message)">关联联系人</FluentButton>
              <form v-if="linkMessageId === message.id" class="mail-contact-menu" @submit.prevent="saveContactLink(message.id)">
                <label>关联到
                  <select v-model="contactTarget">
                    <option value="new">新建联系人</option>
                    <option v-for="item in contacts" :key="item.id" :value="item.id">{{ item.name }}</option>
                  </select>
                </label>
                <label v-if="contactTarget === 'new'">名称<input v-model="contactName" type="text" maxlength="100"></label>
                <FluentButton type="submit" tone="primary" :busy="linkingContact" :disabled="linkingContact">关联</FluentButton>
              </form>
            </div>
            <FluentButton
              v-if="message.folder !== 'drafts'"
              tone="subtle"
              type="button"
              :busy="translating === message.id"
              :aria-pressed="translated.has(message.id)"
              @click="toggleTranslation(message)"
            >{{ translated.has(message.id) ? '显示原文' : '翻译' }}</FluentButton>
          </template>
        </MailWorkspace>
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
.mail-contact { position: relative; }
.mail-contact summary { padding: 6px; cursor: pointer; }
.mail-contact-menu {
  position: absolute;
  z-index: 5;
  inset-inline-end: 0;
  display: grid;
  width: min(230px, 70vw);
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--stroke-divider);
  border-radius: 8px;
  color: var(--text-primary);
  background: var(--app-bg);
  box-shadow: var(--shadow-soft);
}
.mail-contact-menu label { display: grid; gap: 4px; }
.mail-contact-menu button { text-align: start; }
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
  text-decoration: none;
  white-space: nowrap;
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
