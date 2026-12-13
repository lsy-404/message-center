<script setup lang="ts">
import { observeElementRect, useVirtualizer } from '@tanstack/vue-virtual'
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { FluentButton, FluentField, FluentTheme } from '@platform-kit/fluent/vue'
import AppIcon from './AppIcon.vue'
import { appPath } from './base'
import { createMailAccounts } from './mail/accounts'
import { mailErrorText } from './mail/errors'
import MediaCapture from './MediaCapture.vue'
import VoiceMessage from './VoiceMessage.vue'
import MessageTimeline from './MessageTimeline.vue'
import MessageSearch from './MessageSearch.vue'
import ConversationFiles from './ConversationFiles.vue'
import type { IconName } from './icons'
import { createInboxReadGate, createInboxRefreshLoop } from './inbox-refresh.mjs'
import { createLiveSignal } from './live-signal.mjs'
import {
  clearPendingSendRequestKey,
  getPendingSendRequestKey,
  isAcceptedSendResponse,
} from './send-request-key.mjs'
import {
  aggregateContacts,
  buildConversationListModel,
  canEnterConversationListFolder,
  CONTACT_ROW_PREFIX,
  CONVERSATION_PAGE_SIZE,
  conversationPageCount,
  enterConversationListFolder,
  filterConversations,
  MAX_CONVERSATION_LIST_LEVELS,
  normalizeChannelLabel,
  nextConversationPage,
  pageConversations,
  previousConversationPage,
  conversationFolderOf,
  getConversationFolder,
  unreadTotal,
  resolveConversationSelection,
} from './conversation-list.mjs'
import {
  avatarTone,
  buildThreadEntries,
  channelGlyph,
  channelIcon,
  channelTone,
  formatClock,
  formatFullStamp,
  formatListTime,
  formatRelativeAge,
} from './presentation.mjs'
import { splitQqFaces, type QqFaceTable } from './qq-faces.mjs'
import { parseMessageBody, previewText, type CardKind, type MediaKind, type MoneyKind } from './rich-body.mjs'

type ConversationView = 'chat' | 'sms'
type TerminalView = ConversationView | 'mail'
type TerminalRoute = { view: TerminalView, connectorId?: string, conversation?: string, mailMessage?: string, messageId?: string, q?: string }

function conversationViewFor(kind: string): TerminalView {
  if (kind === 'email') return 'mail'
  return kind === 'sms' || kind === 'imessage' ? 'sms' : 'chat'
}

function isTerminalView(value: unknown): value is TerminalView {
  return value === 'chat' || value === 'sms' || value === 'mail'
}

type ConnectorState = 'online' | 'busy' | 'fault' | 'offline'

type AgentAccess = 'none' | 'read' | 'send'
type ProviderSend = 'deny' | 'approval' | 'allow'

type FilterRule = { type: 'sender' | 'body' | 'regex', pattern: string }

type FilterSettings = {
  enabled: boolean
  linkDrop: boolean
  spamKeywords: boolean
  alwaysQuiet: boolean
  customRules: FilterRule[]
  allowlist: string[]
}

type FilterDraft = Omit<FilterSettings, 'allowlist' | 'alwaysQuiet'> & { allowlistText: string, dirty: boolean }

type FilteredMessage = {
  id: string
  connectorId: string
  channelLabel: string
  accountLabel: string
  conversationTitle: string
  senderName: string
  body: string
  occurredAt: string
  rule: string
  detail: string
}

type Connector = {
  id: string
  kind: string
  channelLabel?: string | null
  accountLabel: string
  displayName: string
  phoneNumber?: string
  mode: string
  state: ConnectorState
  capabilities: string[]
  lastSeenAt?: string | null
  statusError?: string | null
  native: boolean
  nativeDesktop: string | null
  agentAccess: AgentAccess
  providerSend: ProviderSend
  filter: FilterSettings
  activity?: Activity | null
}

type Activity = { id: string, kind: string, startedAt: string, messageId?: string }

type Contact = {
  id: string
  name: string
  note: string
  conversationIds: string[]
  defaultConversationId: string
}

type ContactSuggestion = {
  key: string
  name: string
  contactId: string | null
  conversationIds: string[]
}

type Conversation = {
  id: string
  connectorId: string
  connectorKind: string
  peerNumber?: string
  previewConnectorId?: string
  connectorChannelLabel?: string | null
  conversationType?: string | null
  placement?: string | null
  pinned?: boolean
  muted?: boolean
  title: string
  avatarLabel?: string | null
  avatarPath?: string | null
  unreadCount: number
  lastMessagePreview?: string | null
  lastMessageAt?: string | null
  connectorState: ConnectorState
  capabilities: string[]
  contactId?: string
  members?: Conversation[]
}

type ConversationListItem = Pick<Conversation,
  'id' | 'title' | 'avatarLabel' | 'avatarPath' | 'unreadCount' | 'lastMessagePreview' | 'lastMessageAt' | 'placement'
  | 'pinned' | 'muted' | 'conversationType' | 'contactId'
> & { channel: string, channels: string[], smsSource: string }

type Attachment = {
  id: string
  fileName: string
  mimeType?: string | null
  sizeBytes?: number | null
  downloadable?: boolean
  previewUrl?: string
  presentation?: 'sticker'
}

type ReplyPreview = {
  sourceText: string
  sourceTextTruncated: boolean
  sourceExpired: boolean
}

type Message = {
  id: string
  conversationId: string
  connectorId?: string
  channelLabel?: string
  accountLabel?: string
  direction: 'inbound' | 'outbound' | string
  senderName: string
  senderAvatarPath?: string | null
  body: string
  reply?: ReplyPreview | null
  presentation?: 'system'
  contentType: string
  occurredAt: string
  deliveryState?: string | null
  sendError?: string
  queueClass?: string | null
  authorRole?: 'contact' | 'owner' | 'agent' | string | null
  agentRead?: boolean | null
  attachments: Attachment[]
  localMedia?: boolean
  retryable?: boolean
  recallable?: boolean
  recallUntil?: string
  recallError?: string
}

type StatusInfo = { label: string, tone: 'muted' | 'success' | 'warning' | 'danger', icon: IconName }

type Snapshot = {
  connectors: Connector[]
  conversations: Conversation[]
  contacts: Contact[]
  messages: Message[]
  hasMoreMessages: boolean
  timelineRevision?: string
  members: string[]
  selectedConversationId: string | null
  filteredCount: number
}

type StagedAttachment = Attachment & { sha256?: string }
type DraftFile = Attachment & {
  source?: File
  pending?: Promise<void>
  ready?: StagedAttachment
  error?: string
}
type AvatarRetryState = {
  revision: number
  failures: number
  retryAt: number
  phase: 'failed' | 'loading' | 'loaded'
}

const emptySnapshot = (): Snapshot => ({ connectors: [], conversations: [], contacts: [], messages: [], hasMoreMessages: false, members: [], selectedConversationId: null, filteredCount: 0 })
const snapshot = ref<Snapshot>(emptySnapshot())
const initialParams = new URLSearchParams(window.location.search)
const standaloneMail = window.location.pathname === appPath('/mail')
const embedded = window.parent !== window
const initialViewParam = initialParams.get('view')
const initialView = standaloneMail || initialParams.has('mailMessage') ? 'mail'
  : isTerminalView(initialViewParam) ? initialViewParam : 'chat'
const initialConversationId = initialView === 'mail' ? '' : initialParams.get('conversation') || ''
const activeView = ref<TerminalView>(initialView)
const conversationView = ref<ConversationView>(initialView === 'sms' ? 'sms' : 'chat')
const selectedId = ref(initialConversationId)
let unscopedConversationId = !initialViewParam ? initialConversationId : ''
const pendingMessageFocus = ref(initialView === 'mail' ? '' : initialParams.get('messageId') || '')
const focusedMessageId = ref('')
const historicalThread = ref(false)
let aroundRequest: AbortController | undefined
const searchOpen = ref<'all' | 'conversation' | ''>('')
const conversationFilesOpen = ref(false)
const mailRoute = ref({
  conversationId: initialView === 'mail' ? initialParams.get('conversation') || '' : '',
  messageId: initialParams.get('mailMessage') || '',
  query: initialView === 'mail' ? initialParams.get('q') || '' : '',
})
const mailMounted = ref(initialView === 'mail')
const showMail = computed(() => activeView.value === 'mail')
const selectedContactId = ref('')
const initialSource = initialView === 'sms' ? initialParams.get('connectorId') || '' : ''
const activeFilter = ref(initialSource ? 'sms' : 'all')
const activeConnectorId = ref(initialSource)
const conversationListPath = ref<string[]>([])
const conversationSearch = ref(initialView === 'mail' ? '' : initialParams.get('q') || '')
const unreadOnly = ref(false)
const manualRefreshing = ref(false)
const nowTick = ref(Date.now())
const conversationPage = ref(0)
const conversationListElement = ref<HTMLElement | null>(null)
const showInstances = ref(false)
const showFiltered = ref(false)
const filteredMessages = ref<FilteredMessage[]>([])
const filteredLoading = ref(false)
const filterDrafts = ref<Record<string, FilterDraft>>({})
const overlayPane = computed(() => showInstances.value || showFiltered.value || showMail.value)
const mobileThread = ref(Boolean(initialConversationId))
const loading = ref(true)
const detailLoading = ref(false)
let deploymentId: string | undefined
const refreshReason = ref('')
const draft = ref('')
const staged = ref<DraftFile[]>([])
const toast = ref('')
const MailView = defineAsyncComponent(() => import('./mail/MailView.vue'))
const MailAccountsPanel = defineAsyncComponent(() => import('./mail/MailAccountsPanel.vue'))
const mail = createMailAccounts(api)
const mailConversations = computed(() => snapshot.value.conversations.filter((item) => item.connectorKind === 'email'))
const smsSourceId = computed(() => conversationView.value === 'sms' ? activeConnectorId.value : '')
function inConversationScope(item: Conversation) {
  return conversationViewFor(item.connectorKind) === conversationView.value
    && (!smsSourceId.value || item.connectorId === smsSourceId.value)
}
const scopedConversations = computed(() => snapshot.value.conversations.filter(inConversationScope))
const mailUnread = computed(() => unreadTotal(mailConversations.value))
const smsConnectors = computed(() => snapshot.value.connectors.filter((item) => conversationViewFor(item.kind) === 'sms'))
const smsSource = computed(() => smsConnectors.value.find((item) => item.id === smsSourceId.value))
const smsReachable = computed(() => smsConnectors.value.some((item) => item.state === 'online' || item.state === 'busy'))
const smsSendConnectors = computed(() => smsConnectors.value.filter((item) =>
  (!smsSourceId.value || item.id === smsSourceId.value) && item.kind === 'sms'
  && item.capabilities.includes('send_text') && item.capabilities.includes('start_sms'),
))
const newSmsOpen = ref(false)
const newSmsConnector = ref('')
const newSmsNumber = ref('')
const newSmsBusy = ref(false)

async function openNewSms() {
  if (newSmsBusy.value) return
  const raw = newSmsNumber.value
  const number = raw.replace(/[ ()-]/g, '')
  if (!/^[+0-9 ()-]+$/.test(raw) || !/^\+?[0-9]{3,15}$/.test(number)) {
    notify('请输入 3 至 15 位电话号码，可在开头使用 +。')
    return
  }
  if (!smsSendConnectors.value.some((item) => item.id === newSmsConnector.value)) {
    notify('请选择短信线路。')
    return
  }
  newSmsBusy.value = true
  try {
    const result = await api<{ conversationId: string }>('/api/sms/conversations', postJson('POST', {
      connectorId: newSmsConnector.value, number,
    }))
    cancelInboxRead()
    storeComposer()
    selectedContactId.value = ''
    selectedId.value = result.conversationId
    restoreComposer(result.conversationId)
    mobileThread.value = true
    newSmsOpen.value = false
    newSmsNumber.value = ''
    await load(result.conversationId)
  } catch (error) {
    notify(`打开短信会话失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    newSmsBusy.value = false
  }
}

const SMS_CONNECTION_ERRORS: Record<string, string> = {
  messages_db_unavailable: '找不到 Mac 上的「信息」数据库。请确认桥接以已登录「信息」的 macOS 用户运行。',
  messages_permission_denied: '桥接无法读取「信息」数据库。请开启运行桥接的程序的「完全磁盘访问权限」。',
  messages_db_changed: '「信息」数据库已更换。请核对当前 macOS 用户及其数据库配置。',
  messages_db_incompatible: '当前 macOS 的「信息」数据库格式暂不受支持。',
  messages_line_changed: '短信线路与设备配置不一致。请核对 Mac 上的线路设置。',
  messages_line_invalid: '短信线路配置无效。请检查桥接的线路标识。',
  messages_cursor_invalid: '短信同步记录无法读取。请检查设备桥接状态。',
  messages_event_too_large: '一条短信超过桥接的同步上限。',
  messages_scan_failed: 'Mac 上的消息读取失败。请检查设备桥接日志。',
}
const smsUnread = computed(() => unreadTotal(snapshot.value.conversations.filter((item) => conversationViewFor(item.connectorKind) === 'sms')))
const chatUnread = computed(() => unreadTotal(snapshot.value.conversations.filter((item) => conversationViewFor(item.connectorKind) === 'chat')))
function reportUnread() {
  parentMessage({ type: 'terminal-counts', unread: { chat: chatUnread.value, mail: mailUnread.value, sms: smsUnread.value } })
}
watch([chatUnread, mailUnread, smsUnread], reportUnread)
const conversationPositions = new Map<ConversationView, { id: string, contactId: string, filter: string, connectorId: string, path: string[], query: string, unread: boolean, mobile: boolean }>()
const inboxReads = createInboxReadGate()
let returningToLatest = false
let inboxTimeout: number | undefined
let refreshLoop: ReturnType<typeof createInboxRefreshLoop> | undefined
const liveSignal = createLiveSignal(() => { if (refreshAllowed()) refreshLoop?.wake() })
let toastTimer: number | undefined
let clockTimer: number | undefined
let threadScopeKey = ''
let historyPrefetchReady = false
const historyError = ref<HistoryDirection | null>(null)
const visibleGroupStarts = new Set<string>()
let historyGeneration = 0
let historyRequest: AbortController | undefined

function resetHistory() {
  releaseReadingAnchor()
  historyGeneration += 1
  historyPrefetchReady = false
  historyError.value = null
  historyRequest?.abort()
  historyRequest = undefined
  visibleGroupStarts.clear()
}
watch(() => [selectedContactId.value, selectedId.value], resetHistory, { flush: 'sync' })
const draftCache = new Map<string, { body: string, files: DraftFile[], mentions: string[] }>()
const acceptedMessages = ref(new Map<string, Message>())
const avatarRetryStates = ref(new Map<string, AvatarRetryState>())
const mediaSizes = reactive(new Map<string, { width: number, height: number }>())
const AVATAR_RETRY_BASE_MS = 5_000
const AVATAR_RETRY_MAX_MS = 60_000

const selectedConversation = computed(() =>
  scopedConversations.value.find((item) => item.id === selectedId.value) ?? null,
)
const qqGroupFilesAvailable = computed(() => selectedConversation.value?.connectorKind === 'qq'
  && selectedConversation.value.conversationType === 'group')
const selectedConversationConnector = computed(() =>
  snapshot.value.connectors.find((item) => item.id === selectedConversation.value?.connectorId) ?? null,
)
const selectedContact = computed(() =>
  snapshot.value.contacts.find((item) => item.id === selectedContactId.value) ?? null,
)
const contactsWithChannels = computed(() => snapshot.value.contacts.map((contact) => ({
  ...contact,
  channels: contact.conversationIds.flatMap((id) => {
    const item = snapshot.value.conversations.find((entry) => entry.id === id)
    return item ? [{
      id: item.id, view: conversationViewFor(item.connectorKind), label: channelLabel(item),
      account: connectorAccount(item.connectorId), title: item.title,
    }] : []
  }),
})))
const searchScope = computed(() => selectedConversation.value ? {
  id: selectedConversation.value.id,
  title: selectedContact.value?.name || selectedConversation.value.title,
  contactId: selectedContactId.value || undefined,
} : undefined)
const contactMembers = computed(() => (selectedContact.value?.conversationIds ?? [])
  .map((id) => snapshot.value.conversations.find((item) => item.id === id))
  .filter((item): item is Conversation => Boolean(item)))
const selectionKey = computed(() => selectedContactId.value
  ? `${CONTACT_ROW_PREFIX}${selectedContactId.value}` : selectedId.value)
const listItems = computed<Conversation[]>(() =>
  aggregateContacts(scopedConversations.value, snapshot.value.contacts) as Conversation[],
)
const nativeDesktops = computed(() => {
  const groups = new Map<string, { key: string, connectors: Connector[] }>()
  for (const connector of snapshot.value.connectors) {
    if (!connector.native) continue
    const key = connector.nativeDesktop || connector.id
    const group = groups.get(key)
    if (group) group.connectors.push(connector)
    else groups.set(key, { key, connectors: [connector] })
  }
  const desktops = [...groups.values()].map((group) => {
    const ids = new Set(group.connectors.map((connector) => connector.id))
    return {
      key: group.key,
      state: worstState(group.connectors),
      channel: [...new Set(group.connectors.map((connector) => channelLabel(connector)))].join(' · '),
      account: group.connectors.map((connector) => connector.accountLabel).join(' · '),
      unread: unreadTotal(snapshot.value.conversations.filter((item) => ids.has(item.connectorId))),
      connector: group.connectors[0],
      busy: group.connectors.find((connector) => connector.activity) ?? null,
      src: `/devices/desktop?desktop=${encodeURIComponent(group.key)}`,
    }
  })
  return desktops.map((desktop) => ({
    ...desktop,
    label: desktops.filter((item) => item.channel === desktop.channel).length > 1
      ? `${desktop.channel} · ${desktop.account}` : desktop.channel,
  }))
})
const activeNativeDesktop = computed(() => viewMode.value === 'native'
  ? nativeDesktops.value.find((item) => item.key === nativeDesktopKey.value) ?? null : null)
const nativeViewActive = computed(() => !!activeNativeDesktop.value)

const ACTIVITY_LABELS: Record<string, string> = {
  send: '发送消息', recall: '撤回消息', pat: '拍一拍', fetch: '获取文件',
}
const aborting = ref('')
const nativeBusy = computed(() => activeNativeDesktop.value?.busy ?? null)

async function abortOperation(connector: Connector | null | undefined) {
  const activity = connector?.activity
  if (!connector || !activity) return
  aborting.value = activity.id
  try {
    await api(`/api/connectors/${encodeURIComponent(connector.id)}/abort`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ operationId: activity.id }),
    })
  } catch (error) {
    aborting.value = ''
    const code = error instanceof Error ? error.message : String(error)
    notify(`终止失败：${code === 'operation_not_running' ? '操作已结束' : code === 'device_unreachable' ? '设备未连接' : code}`)
  }
}
const filters = computed(() => {
  const summarize = (items: Conversation[]) => ({
    count: items.length,
    unread: unreadTotal(items),
  })
  // One entry per source and account, as each desktop is its own entry in the native view.
  const sources = new Map<string, Connector[]>()
  for (const connector of snapshot.value.connectors) {
    if (conversationView.value === 'sms'
      ? conversationViewFor(connector.kind) !== 'sms'
      : !scopedConversations.value.some((item) => item.connectorId === connector.id)) continue
    const label = channelLabel(connector)
    sources.set(label, [...(sources.get(label) ?? []), connector])
  }
  return [
    { id: 'all', label: conversationView.value === 'sms' ? '全部线路' : '全部', channel: '', connectorId: '', state: null,
      ...summarize(smsSourceId.value ? aggregateContacts(
        snapshot.value.conversations.filter((item) => conversationViewFor(item.connectorKind) === 'sms'), snapshot.value.contacts,
      ) : listItems.value) },
    ...[...sources.entries()].flatMap(([label, connectors]) => connectors.map((connector) => ({
      id: conversationView.value === 'sms' ? 'sms' : connector.kind === 'qq' ? 'protocol:qq' : `channel:${label}`,
      label: conversationView.value === 'sms' ? sourceName(connector)
        : connectors.length > 1 ? `${label} · ${connector.accountLabel}` : label,
      channel: label,
      connectorId: connector.id,
      state: connector.state as ConnectorState | null,
      ...summarize(snapshot.value.conversations.filter((item) => item.connectorId === connector.id)),
    }))),
  ]
})
const orderedFilters = computed(() => {
  const [all, ...rest] = filters.value
  const rank = (id: string) => {
    const index = navOrder.value.indexOf(id)
    return index < 0 ? Infinity : index
  }
  return [all, ...rest.map((filter, index) => ({ filter, index }))
    .sort((a, b) => rank(a.filter.connectorId) - rank(b.filter.connectorId) || a.index - b.index)
    .map((entry) => entry.filter)]
})
const navItems = computed(() => {
  const [all, ...rest] = orderedFilters.value
  const items = [{ ...all, desktopKey: '', members: [] as string[] }]
  const desktopOf = new Map<string, string>()
  if (nativeViewActive.value) {
    for (const connector of snapshot.value.connectors) {
      const key = connector.nativeDesktop || connector.id
      if (connector.native) desktopOf.set(connector.id, key)
    }
  }
  const placed = new Set<string>()
  for (const filter of rest) {
    const key = desktopOf.get(filter.connectorId)
    const desktop = key === undefined ? undefined : nativeDesktops.value.find((item) => item.key === key)
    if (!desktop) {
      items.push({ ...filter, desktopKey: '', members: [filter.connectorId] })
    } else if (!placed.has(desktop.key)) {
      placed.add(desktop.key)
      items.push({
        id: `native:${desktop.key}`, label: desktop.label, channel: desktop.channel,
        count: 0, unread: desktop.unread, desktopKey: desktop.key, connectorId: '', state: desktop.state as ConnectorState | null,
        members: rest.filter((item) => desktopOf.get(item.connectorId) === desktop.key).map((item) => item.connectorId),
      })
    }
  }
  return items
})
const connectorCounts = computed(() => {
  const counts: Record<ConnectorState, number> = { online: 0, busy: 0, fault: 0, offline: 0 }
  for (const connector of snapshot.value.connectors) counts[connector.state in counts ? connector.state : 'offline'] += 1
  return counts
})
const reachableConnectorCount = computed(() => connectorCounts.value.online + connectorCounts.value.busy)
const activeFilterLabel = computed(() => {
  const entry = filters.value.find((item) => item.id === activeFilter.value && item.connectorId === activeConnectorId.value)
  if (smsSource.value?.phoneNumber) return smsSource.value.phoneNumber
  if (entry && entry.id !== 'all') return entry.label
  if (activeConnectorId.value) {
    const connector = snapshot.value.connectors.find((item) => item.id === activeConnectorId.value)
    if (connector) return sourceName(connector)
  }
  return activeFilter.value === 'all' ? (conversationView.value === 'sms' ? '短信' : '收件箱') : activeFilter.value.slice('channel:'.length)
})
const isQQRootScope = computed(() => activeFilter.value === 'protocol:qq'
  || (activeFilter.value.startsWith('channel:')
    && normalizeChannelLabel(activeFilter.value.slice('channel:'.length)) === 'QQ'))
const isWeChatRootScope = computed(() => activeFilter.value.startsWith('channel:')
  && normalizeChannelLabel(activeFilter.value.slice('channel:'.length)) === '微信')
const folderScopeKinds = computed<Array<'qq' | 'wechat'>>(() => {
  const connector = activeConnectorId.value
    ? snapshot.value.connectors.find((item) => item.id === activeConnectorId.value)
    : undefined
  if (connector) return connector.kind === 'qq' || connector.kind === 'wechat' ? [connector.kind] : []
  if (activeFilter.value === 'all') return conversationView.value === 'chat' ? ['qq', 'wechat'] : []
  return isQQRootScope.value ? ['qq'] : isWeChatRootScope.value ? ['wechat'] : []
})
const conversationFilterOptions = () => ({
  connectorKind: activeFilter.value === 'protocol:qq' ? 'qq' : undefined,
  connectorId: activeConnectorId.value,
  channelLabel: smsSourceId.value || activeFilter.value === 'all' || activeFilter.value === 'protocol:qq'
    ? '' : activeFilter.value.slice('channel:'.length),
  query: conversationSearch.value,
  unreadOnly: unreadOnly.value,
  getChannelLabel: channelLabel,
})
const filteredConversations = computed(() => filterConversations(
  listItems.value, conversationFilterOptions(),
))
const conversationListModel = computed(() => buildConversationListModel(filteredConversations.value, {
  path: conversationListPath.value,
  scopeKinds: folderScopeKinds.value,
  selectedId: selectionKey.value,
  rootTitle: activeFilterLabel.value,
}))
const displayedConversations = computed(() => conversationListModel.value.conversations)
const displayedUnread = computed(() => unreadTotal(conversationListModel.value.scopeConversations))
const displayedConversationCount = computed(() => conversationListModel.value.scopeConversations.length)
const listFolders = computed(() => conversationListModel.value.folders)
const conversationListTitle = computed(() => conversationListPath.value.length
  ? getConversationFolder(conversationListPath.value[0])?.title ?? '' : activeFilterLabel.value)
const conversationListBreadcrumbs = computed(() => [
  activeFilterLabel.value,
  ...conversationListPath.value.map((folderId) => getConversationFolder(folderId)?.title ?? ''),
].filter(Boolean))
const visibleConversations = computed(() => pageConversations(
  displayedConversations.value,
  conversationPage.value,
  CONVERSATION_PAGE_SIZE,
))
const totalConversationPages = computed(() => conversationPageCount(displayedConversations.value.length))
const conversationRangeStart = computed(() => displayedConversations.value.length
  ? conversationPage.value * CONVERSATION_PAGE_SIZE + 1 : 0)
const conversationRangeEnd = computed(() => Math.min(
  (conversationPage.value + 1) * CONVERSATION_PAGE_SIZE,
  displayedConversations.value.length,
))
const conversationRows = computed<ConversationListItem[]>(() => visibleConversations.value.map((conversation) => ({
  id: conversation.id,
  title: conversation.title,
  avatarLabel: conversation.avatarLabel,
  avatarPath: conversation.avatarPath,
  unreadCount: conversation.unreadCount,
  lastMessagePreview: conversation.lastMessagePreview,
  lastMessageAt: conversation.lastMessageAt,
  placement: conversation.placement,
  pinned: conversation.pinned,
  muted: conversation.muted,
  conversationType: conversation.conversationType,
  contactId: conversation.contactId,
  channel: channelLabel(conversation),
  smsSource: conversationView.value === 'sms' ? connectorAccount(conversation.previewConnectorId || conversation.connectorId) : '',
  channels: conversation.members
    ? [...new Set(conversation.members.map((member) => channelLabel(member)))] : [],
})))

watch([activeFilter, activeConnectorId, conversationSearch, unreadOnly, conversationListPath], async () => {
  conversationPage.value = 0
  await nextTick()
  conversationListElement.value?.scrollTo(0, 0)
  if (conversationListPath.value.length) {
    applyConversationSelection(conversationListModel.value.selectionConversations)
  }
})

watch([conversationSearch, unreadOnly], () => {
  if (conversationView.value === 'sms' && !mobileThread.value && !overlayPane.value && !pendingMessageFocus.value) {
    applyConversationSelection(conversationListModel.value.selectionConversations)
  }
})

const threadEntries = computed(() => {
  const messages = snapshot.value.messages
  const members = selectedContact.value?.conversationIds ?? [selectedId.value]
  const pending = historicalThread.value ? [] : [...acceptedMessages.value.values()].filter((message) =>
    members.includes(message.conversationId)
      && (!selectedContact.value || scopedConversations.value.some((item) => item.id === message.conversationId))
      && !messages.some((item) => item.id === message.id),
  )
  const ordered = pending.length
    ? [...messages, ...pending].sort((left, right) =>
        Number(left.deliveryState?.startsWith('local_') ?? false) - Number(right.deliveryState?.startsWith('local_') ?? false)
        || left.occurredAt.localeCompare(right.occurredAt))
    : messages
  // Keep the top of each virtual item aligned with its message when a page is prepended.
  const entries = buildThreadEntries(ordered, nowTick.value)
  const rows = []
  for (const [index, entry] of entries.entries()) {
    if (entry.kind === 'day') continue
    const previous = entries[index - 1]
    rows.push({
      ...entry, continuation: entry.continuation && !visibleGroupStarts.has(entry.key),
      day: previous?.kind === 'day' ? previous : null,
    })
  }
  return rows
})

function threadRow(entry: (typeof threadEntries.value)[number]) {
  const blocks = parseMessageBody(messageBody(entry.message)).filter((block) =>
    !entry.message.reply || block.type !== 'quote' || block.author || block.text,
  )
  const { attachments } = entry.message
  const voiceIndex = blocks.findIndex((block) => block.type === 'media' && block.kind === 'voice')
  const voiceFile = voiceIndex >= 0 ? attachments.find(isAudio) : undefined
  const solo = blocks.length === 1 && !attachments.length ? blocks[0] : null
  const facesOnly = solo?.type === 'text' && solo.text.startsWith('[') && textParts(solo.text).every(part => part.type === 'face')
  const imagesOnly = !entry.message.reply && (facesOnly || (!blocks.length && attachments.length > 0 && attachments.every(isImage)))
  const recalled = entry.message.deliveryState === 'recalled'
  const explicitSystemText = recalled ? '你撤回了一条消息'
    : entry.message.presentation === 'system' && entry.message.direction === 'inbound'
      && entry.message.attachments.length === 0 && entry.message.body.trim()
      ? entry.message.body : ''
  return {
    ...entry,
    byAgent: isAgentMessage(entry.message),
    delivery: deliveryStateInfo(entry.message),
    aiRead: entry.message.direction === 'outbound' ? null : entry.message.agentRead ?? null,
    blocks,
    voiceIndex,
    voiceFile,
    imagesOnly,
    attachments: voiceFile ? attachments.filter(file => file !== voiceFile) : attachments,
    // A lone pat reads as a system line; a lone card or transfer is its own bubble.
    systemText: explicitSystemText || (solo?.type === 'notice' ? solo.text : ''),
    systemPresentation: explicitSystemText ? 'system' : solo?.type === 'notice' ? 'notice' : '',
    bare: solo?.type === 'card' || solo?.type === 'money',
  }
}

const messageScrollEl = ref<HTMLElement | null>(null)
const THREAD_TOP = 60
const HISTORY_PREFETCH_DISTANCE = 15
const observeThreadRect: typeof observeElementRect<HTMLElement> = (list, update) => observeElementRect(list, (rect) => {
  const previous = list.scrollRect
  const follow = list.options.followOnAppend && list.options.count && previous?.height && rect.height
    && (previous.height !== rect.height || previous.width !== rect.width)
    && list.getTotalSize() - (list.scrollOffset ?? 0) - previous.height <= list.options.scrollEndThreshold
  update(rect)
  if (follow) list.scrollToEnd()
})
const threadVirtualizer = useVirtualizer(computed(() => {
  const entries = threadEntries.value
  return {
    count: entries.length,
    getScrollElement: () => messageScrollEl.value,
    observeElementRect: observeThreadRect,
    getItemKey: (index: number) => entries[index].key,
    estimateSize: (index: number) => entries[index].continuation ? 46 : 80,
    overscan: 8,
    paddingStart: entries.length ? THREAD_TOP : 0,
    scrollPaddingStart: THREAD_TOP,
    paddingEnd: entries.length ? 12 : 0,
    anchorTo: 'end' as const,
    followOnAppend: !historicalThread.value,
    scrollEndThreshold: 2,
  }
}))
const virtualThreadRows = computed(() => threadVirtualizer.value.getVirtualItems().flatMap((item) => {
  const entry = threadEntries.value[item.index]
  const next = threadEntries.value[item.index + 1]
  return entry ? [{
    key: item.key, index: item.index, start: item.start, row: threadRow(entry),
    nextDay: next?.day, grouped: next?.continuation,
  }] : []
}))
const threadTotalSize = computed(() => threadVirtualizer.value.getTotalSize())
const timeline = ref<InstanceType<typeof MessageTimeline>>()
const timelineRevision = ref('')
const readingTime = computed(() => {
  const list = threadVirtualizer.value
  const entries = threadEntries.value
  const offset = list.scrollOffset ?? 0
  if (!entries.length) return ''
  if (focusedMessageId.value && list.range && (list.isAtEnd() || offset <= 2)) {
    const visible = entries.slice(list.range.startIndex, list.range.endIndex + 1)
    const target = visible.find(entry => entry.key === focusedMessageId.value)
    if (target) return target.message.occurredAt
  }
  if (list.isAtEnd()) return entries.at(-1)!.message.occurredAt
  const index = list.getVirtualItemForOffset(offset + THREAD_TOP + 1)?.index ?? 0
  return entries[index]?.message.occurredAt ?? ''
})
const showLatest = computed(() => {
  const list = threadVirtualizer.value
  return historicalThread.value || list.getDistanceFromEnd() > (list.scrollRect?.height || 0)
})

async function locateHour(messageId: string) {
  const selection = selectedId.value
  const located = await focusThreadMessage(messageId)
  if (selectedId.value !== selection || aroundRequest || located === undefined) return
  if (located) {
    writeTerminalRoute({ view: conversationView.value, conversation: selection, messageId, q: routeFromUrl().q })
  } else {
    void timeline.value?.refresh()
  }
}

function releaseReadingAnchor() {
  threadVirtualizer.value.shouldAdjustScrollPositionOnItemSizeChange = undefined
  threadVirtualizer.value.cancelScroll()
}

function takeOverReading() {
  releaseReadingAnchor()
  if (returningToLatest) cancelInboxRead()
  if (aroundRequest) {
    aroundRequest.abort()
    aroundRequest = undefined
    resumeHistoryPrefetch()
  }
}

function measureThreadRow(element: unknown) {
  threadVirtualizer.value.measureElement(element as Element | null)
}

const hasKnownConversationActivity = computed(() => Boolean(
  selectedConversation.value?.lastMessageAt || selectedConversation.value?.lastMessagePreview?.trim(),
))

const connectorReachable = computed(() => selectedConversationConnector.value?.state === 'online'
  || selectedConversationConnector.value?.state === 'busy')
const canSendText = computed(() => Boolean(connectorReachable.value && selectedConversation.value?.capabilities.includes('send_text')))
const deviceConversation = computed(() => selectedConversationConnector.value?.mode === 'device_relay')
const maxTextLength = 20_000
const canSendFiles = computed(() => {
  if (!connectorReachable.value) return false
  const capabilities = selectedConversation.value?.capabilities ?? []
  return capabilities.includes('send_files') || capabilities.includes('send_images') || capabilities.includes('send_video')
})
const fileAccept = computed(() => {
  const capabilities = selectedConversation.value?.capabilities ?? []
  if (capabilities.includes('send_files')) return undefined
  return [
    ...(capabilities.includes('send_images') ? ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/heic'] : []),
    ...(capabilities.includes('send_video')
      ? ['video/mp4', 'video/quicktime', 'video/webm', 'video/x-msvideo', 'video/x-matroska']
      : []),
  ].join(',') || undefined
})
const canSend = computed(() => {
  const hasText = Boolean(draft.value.trim())
  const hasFiles = staged.value.length > 0
  return Boolean(selectedConversation.value)
    && (hasText || hasFiles)
    && (!hasText || (canSendText.value && draft.value.length <= maxTextLength))
    && (!hasFiles || (canSendFiles.value
      && staged.value.every((file) => !file.error && supportsAttachment(
        selectedConversation.value?.capabilities ?? [], file.mimeType, file.fileName,
      ))))
})

function filterConnectors(filterId: string, connectorId = '') {
  return snapshot.value.connectors.filter((connector) => {
    if (connectorId) return connector.id === connectorId
    if (filterId === 'protocol:qq') return connector.kind === 'qq'
    if (filterId.startsWith('channel:')) return channelLabel(connector) === filterId.slice('channel:'.length)
    return false
  })
}

function channelLabel(item: Connector | Conversation | null | undefined) {
  if (!item) return '未知'
  if ('channelLabel' in item && item.channelLabel) return normalizeChannelLabel(item.channelLabel)
  if ('connectorChannelLabel' in item && item.connectorChannelLabel) {
    return normalizeChannelLabel(item.connectorChannelLabel)
  }
  const kind = 'kind' in item ? item.kind : item.connectorKind
  return normalizeChannelLabel(
    ({ im: '即时消息', email: '邮箱', sms: '短信', voice: '语音', webhook: 'Webhook' } as Record<string, string>)[kind] || kind,
  )
}

function capLabel(capability: string) {
  return ({
    receive_text: '收文字', send_text: '发文字', receive_files: '收附件', send_files: '发附件',
    receive_images: '收图片', send_images: '发图片', receive_video: '收视频', send_video: '发视频',
    threads: '会话串', reactions: '回应', recall: '撤回',
  } as Record<string, string>)[capability] || capability
}

function capabilityGroups(capabilities: string[]) {
  return [
    { id: 'receive', label: '接收', items: capabilities.filter((item) => item.startsWith('receive_')) },
    { id: 'send', label: '发送', items: capabilities.filter((item) => item.startsWith('send_')) },
    {
      id: 'other',
      label: '其他',
      items: capabilities.filter((item) => !item.startsWith('receive_') && !item.startsWith('send_')),
    },
  ].filter((group) => group.items.length)
}

function modeLabel(mode: string) {
  return ({ device_relay: '设备中继', cloud_relay: '云端中继', webhook: 'Webhook' } as Record<string, string>)[mode] || mode
}

function supportsAttachment(capabilities: string[], mimeType?: string | null, fileName = '') {
  if (capabilities.includes('send_files')) return true
  const mime = String(mimeType || '').toLowerCase()
  const extension = fileName.includes('.') ? fileName.split('.').at(-1)?.toLowerCase() || '' : ''
  const image = ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/heic'].includes(mime)
    || (!mime && ['png', 'jpg', 'jpeg', 'gif', 'webp', 'heic'].includes(extension))
  const video = ['video/mp4', 'video/quicktime', 'video/webm', 'video/x-msvideo', 'video/x-matroska'].includes(mime)
    || (!mime && ['mp4', 'mov', 'm4v', 'webm', 'avi', 'mkv'].includes(extension))
  return (image && capabilities.includes('send_images')) || (video && capabilities.includes('send_video'))
}

function initials(value?: string | null) {
  const text = String(value || '?').trim()
  const words = text.split(/\s+/).filter(Boolean)
  if (words.length > 1 && /^[\x21-\x7e]+$/.test(words.join(''))) {
    return words.slice(0, 2).map((word) => word[0]).join('').toUpperCase()
  }
  return [...text].slice(0, 2).join('') || '?'
}

const STATE_LABELS: Record<ConnectorState, string> = { online: '在线', busy: '忙', fault: '故障', offline: '离线' }
const STATE_SEVERITY: ConnectorState[] = ['online', 'busy', 'offline', 'fault']

function statusLabel(state?: string | null) {
  return STATE_LABELS[state as ConnectorState] ?? STATE_LABELS.offline
}

function worstState(connectors: Connector[]): ConnectorState {
  return connectors.reduce<ConnectorState>((worst, connector) =>
    STATE_SEVERITY.indexOf(connector.state) > STATE_SEVERITY.indexOf(worst) ? connector.state : worst, 'online')
}

function statusIcon(state: ConnectorState) {
  return state === 'online' ? 'plugConnected' : state === 'busy' ? 'clock' : state === 'fault' ? 'warning' : 'plugDisconnected'
}

function deliveryStateInfo(message: Message): StatusInfo | null {
  if (message.direction !== 'outbound') return null
  if (message.recallError && message.deliveryState === 'delivered') {
    return { label: `撤回失败：${message.recallError}`, tone: 'warning', icon: 'warning' }
  }
  if (message.deliveryState === 'failed' && message.sendError) {
    const reason = ({
      mention_unavailable: '未选中群成员，请重试',
      mention_identity_unknown: '无法唯一确认群成员，请重新选择',
      mention_mismatch: '群名片不符，请重新选择成员',
    } as Record<string, string>)[message.sendError]
    if (reason) return { label: '发送失败 · ' + reason, tone: 'danger', icon: 'error' }
  }
  return ({
    local_uploading: { label: '上传后发送', tone: 'muted', icon: 'clock' },
    local_waiting: { label: '等待提交', tone: 'muted', icon: 'clock' },
    local_failed: { label: '提交失败', tone: 'danger', icon: 'error' },
    local_paused: { label: '已暂停', tone: 'warning', icon: 'warning' },
    queued: { label: '等待发送', tone: 'muted', icon: 'clock' },
    recalling: { label: '撤回中', tone: 'muted', icon: 'clock' },
    delivered: { label: '已发送', tone: 'success', icon: 'check' },
    sent: { label: '已提交', tone: 'success', icon: 'check' },
    failed: { label: '发送失败', tone: 'danger', icon: 'error' },
    uncertain: { label: '待确认（不可自动重发）', tone: 'warning', icon: 'warning' },
  } as Record<string, StatusInfo>)[message.deliveryState || ''] || null
}

const CARD_ICONS: Record<CardKind, IconName> = {
  miniprogram: 'miniProgram', link: 'link', app: 'miniProgram', forward: 'forward', channels: 'channels',
  music: 'music', location: 'location', contact: 'contact', article: 'article',
}
const MEDIA_ICONS: Record<MediaKind, IconName> = {
  image: 'image', voice: 'voice', video: 'video', file: 'file', sticker: 'sticker', unknown: 'unknown',
}
const MONEY_ICONS: Record<MoneyKind, IconName> = { transfer: 'money', redpacket: 'gift' }

function isAgentMessage(message: Message) {
  return message.direction === 'outbound' && message.authorRole === 'agent'
}

function senderLabel(message: Message) {
  return isAgentMessage(message) ? 'AI 代理' : message.senderName
}

function listTime(value?: string | null) {
  return formatListTime(value, nowTick.value)
}

function relativeAge(value?: string | null) {
  return formatRelativeAge(value, nowTick.value)
}

function isoTime(value?: string | null) {
  if (!value) return undefined
  const date = new Date(value)
  return Number.isNaN(date.valueOf()) ? undefined : date.toISOString()
}

function isFolded(conversation: Pick<Conversation, 'placement'>) {
  return conversation.placement === 'folded' || conversation.placement === 'message_box'
}

function conversationStateText(conversation: ConversationListItem) {
  return [
    conversation.pinned ? '置顶' : '',
    conversation.muted ? '免打扰' : '',
    conversation.conversationType === 'group' ? '群聊' : '',
    conversation.placement === 'message_box' ? '消息盒子' : conversation.placement === 'folded' ? '折叠聊天' : '',
    conversation.unreadCount ? `${conversation.unreadCount} 条未读` : '',
  ].filter(Boolean).join('，')
}

function conversationPreview(conversation: ConversationListItem) {
  const preview = previewText(conversation.lastMessagePreview)
  if (preview) return preview
  return conversation.lastMessageAt ? '最近消息尚未同步' : '暂无消息'
}

function formatBytes(value?: number | null) {
  const bytes = Number(value || 0)
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MiB`
}

function isImage(file: Attachment) {
  return Boolean((file.downloadable || file.previewUrl) && file.mimeType?.startsWith('image/'))
}

function isSticker(file: Attachment) {
  return isImage(file) && file.presentation === 'sticker'
}

function isVideo(file: Attachment) {
  return Boolean(file.downloadable && file.mimeType?.startsWith('video/'))
}

function isAudio(file: Attachment) {
  return Boolean(file.downloadable && file.mimeType?.startsWith('audio/'))
}

function messageBody(message: Message) {
  const body = message.body || ''
  if (message.attachments.length && message.attachments.every(isImage)) {
    const markers = body.match(/\[(?:图片|动画表情|表情)\]/gu)
    if (markers && markers.length <= message.attachments.length && markers.join('') === body.replace(/\s/g, '')) return ''
  }
  const loaded = (file: Attachment) => mediaSizes.has(file.id)
  const budget = {
    photo: message.attachments.filter((file) => isImage(file) && !isSticker(file) && loaded(file)).length,
    sticker: message.attachments.filter((file) => isSticker(file) && loaded(file)).length,
    video: message.attachments.filter(isVideo).length,
    file: message.attachments.filter((file) => file.downloadable && !isImage(file) && !isVideo(file)).length,
  }
  if (!budget.photo && !budget.sticker && !budget.video && !budget.file) return body
  const kinds: Record<string, keyof typeof budget> = { 图片: 'photo', 表情: 'sticker', 动画表情: 'sticker', 视频: 'video', 文件: 'file' }
  return body.split(/\r?\n/).flatMap((line) => {
    const kept = line.replace(/\[(图片|动画表情|表情|视频)\]|^[ \t]*\[文件\].*$/gu, (token, name) => {
      const kind = kinds[name || '文件']
      if (budget[kind] <= 0) return token
      budget[kind] -= 1
      return ''
    })
    return kept !== line && !kept.trim() ? [] : [kept]
  }).join('\n')
}

function rememberMediaSize(file: Attachment, event: Event) {
  const element = event.currentTarget as HTMLImageElement | HTMLVideoElement
  const naturalWidth = element instanceof HTMLImageElement ? element.naturalWidth : element.videoWidth
  const naturalHeight = element instanceof HTMLImageElement ? element.naturalHeight : element.videoHeight
  if (!naturalWidth || !naturalHeight) return
  const scale = isSticker(file) ? Math.min(1, 160 / naturalWidth, 160 / naturalHeight)
    : Math.min(1, 440 / naturalWidth, 420 / naturalHeight)
  const width = Math.max(1, Math.round(naturalWidth * scale))
  const height = Math.max(1, Math.round(naturalHeight * scale))
  const size = mediaSizes.get(file.id)
  if (width !== size?.width || height !== size?.height) {
    mediaSizes.set(file.id, { width, height })
  }
}

function filePath(file: Attachment) {
  return file.previewUrl || appPath(`/api/files/${encodeURIComponent(file.id)}`)
}

function replayGif(event: Event, file: Attachment) {
  const image = (event.currentTarget as HTMLButtonElement).closest('.picture')?.querySelector('img')
  // Reassigning the same src restarts native GIF playback, including finite loops.
  image?.setAttribute('src', filePath(file))
}

function avatarRevision(path?: string | null) {
  return path ? avatarRetryStates.value.get(path)?.revision ?? 0 : 0
}

function avatarSource(path?: string | null) {
  if (!path) return ''
  const revision = avatarRevision(path)
  if (!revision) return path
  const hashIndex = path.indexOf('#')
  const base = hashIndex >= 0 ? path.slice(0, hashIndex) : path
  const hash = hashIndex >= 0 ? path.slice(hashIndex) : ''
  return `${base}${base.includes('?') ? '&' : '?'}avatar-retry=${revision}${hash}`
}

function avatarKey(path?: string | null) {
  return `${path || ''}:${avatarRevision(path)}`
}

function retryDelay(failures: number) {
  return Math.min(AVATAR_RETRY_MAX_MS, AVATAR_RETRY_BASE_MS * (2 ** Math.min(Math.max(failures - 1, 0), 4)))
}

function imageFailed(event: Event) {
  const image = event.currentTarget as HTMLImageElement
  image.classList.add('is-broken')
  const path = image.dataset.avatarPath
  if (!path) return
  const revision = Number(image.dataset.avatarRevision || 0)
  const current = avatarRetryStates.value.get(path)
  if ((current?.revision ?? 0) !== revision || current?.phase === 'failed' || current?.phase === 'loaded') return
  const failures = (current?.failures ?? 0) + 1
  const next = new Map(avatarRetryStates.value)
  next.set(path, {
    revision,
    failures,
    retryAt: Date.now() + retryDelay(failures),
    phase: 'failed',
  })
  avatarRetryStates.value = next
}

function imageLoaded(event: Event) {
  const image = event.currentTarget as HTMLImageElement
  image.classList.remove('is-broken')
  const path = image.dataset.avatarPath
  if (!path) return
  const revision = Number(image.dataset.avatarRevision || 0)
  const current = avatarRetryStates.value.get(path)
  if (!current || current.revision !== revision || current.phase === 'loaded') return
  const next = new Map(avatarRetryStates.value)
  next.set(path, { revision, failures: 0, retryAt: 0, phase: 'loaded' })
  avatarRetryStates.value = next
}

function advanceAvatarRetries(conversations: Conversation[], messages: Message[]) {
  const activePaths = new Set([
    ...conversations.map((item) => item.avatarPath),
    ...messages.map((item) => item.senderAvatarPath),
  ].filter((path): path is string => Boolean(path)))
  const now = Date.now()
  const next = new Map(avatarRetryStates.value)
  let changed = false
  for (const [path, state] of next) {
    if (!activePaths.has(path)) {
      next.delete(path)
      changed = true
    } else if (state.phase === 'failed' && state.retryAt <= now) {
      next.set(path, {
        ...state,
        revision: Math.max(now, state.revision + 1),
        phase: 'loading',
      })
      changed = true
    }
  }
  if (changed) avatarRetryStates.value = next
}

function storeComposer() {
  if (!selectedId.value) return
  if (!draft.value && !staged.value.length) {
    draftCache.delete(selectedId.value)
    return
  }
  draftCache.set(selectedId.value, {
    body: draft.value, files: [...staged.value],
    mentions: rememberedMentions.value.filter((name) => draft.value.includes('@' + name)),
  })
}

function restoreComposer(conversationId: string) {
  const saved = draftCache.get(conversationId)
  mentionPicker.value = null
  draft.value = saved?.body ?? ''
  staged.value = [...(saved?.files ?? [])]
  rememberedMentions.value = [...(saved?.mentions ?? [])]
}

function notify(message: string) {
  toast.value = message
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = '' }, 3000)
}

async function api<T>(path: string, options: RequestInit = {}, attempt = 0): Promise<T> {
  const response = await fetch(appPath(path), { cache: 'no-store', credentials: 'same-origin', ...options })
  const type = response.headers.get('content-type') || ''
  const body = type.includes('json') ? await response.json() : null
  // Requests that arrive while another one is refreshing the session wait for it and try again.
  if (response.status === 503 && body?.error === 'auth_refresh_pending' && attempt < 5) {
    const seconds = Number(response.headers.get('retry-after')) || 1
    await new Promise((resolve) => window.setTimeout(resolve, seconds * 1000))
    return api<T>(path, options, attempt + 1)
  }
  if (response.status === 401) {
    const login = new URL(appPath('/login'), window.location.origin)
    if (standaloneMail) login.searchParams.set('next', window.location.pathname + window.location.search)
    window.top!.location.replace(login.href)
    throw new Error('access_required')
  }
  if (!response.ok) throw new Error(body?.error || `HTTP ${response.status}`)
  return body as T
}

const pushSupported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window
const iosNeedsInstall = (/iPhone|iPad|iPod/.test(navigator.userAgent)
  || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1))
  && !((navigator as Navigator & { standalone?: boolean }).standalone === true
    || window.matchMedia('(display-mode: standalone)').matches)
const pushEnabled = ref(false)
const pushBusy = ref(false)
const pushDevices = ref<{ endpoint: string, label: string, createdAt: string, lastSuccessAt: string | null }[]>([])

function vapidKeyBytes(key: string) {
  const base64 = key.replace(/-/g, '+').replace(/_/g, '/').padEnd(Math.ceil(key.length / 4) * 4, '=')
  return Uint8Array.from(atob(base64), (char) => char.charCodeAt(0))
}

async function currentPushSubscription() {
  const registration = await navigator.serviceWorker.getRegistration(appPath('/'))
  return registration ? registration.pushManager.getSubscription() : null
}

async function refreshPush() {
  if (!pushSupported) return
  try {
    const body = await api<{ devices: typeof pushDevices.value }>('/api/push/subscriptions')
    pushDevices.value = body.devices
    const subscription = await currentPushSubscription()
    pushEnabled.value = Boolean(subscription && body.devices.some((device) => device.endpoint === subscription.endpoint))
  } catch { /* the section stays in its last known state */ }
}

async function enablePush() {
  pushBusy.value = true
  try {
    if (await Notification.requestPermission() !== 'granted') {
      notify('未获得通知权限，请在系统设置中允许')
      return
    }
    const { publicKey } = await api<{ publicKey: string | null }>('/api/push/public-key')
    if (!publicKey) {
      notify('服务器尚未配置推送密钥')
      return
    }
    const registration = await navigator.serviceWorker.ready
    const subscription = await registration.pushManager.getSubscription()
      ?? await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: vapidKeyBytes(publicKey) })
    await api('/api/push/subscriptions', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(subscription.toJSON()),
    })
    await refreshPush()
    notify('已开启手机通知')
  } catch (error) {
    notify(`开启失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    pushBusy.value = false
  }
}

async function disablePush() {
  pushBusy.value = true
  try {
    const subscription = await currentPushSubscription()
    if (subscription) {
      await api('/api/push/subscriptions', {
        method: 'DELETE',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ endpoint: subscription.endpoint }),
      })
      await subscription.unsubscribe()
    }
    await refreshPush()
    notify('已关闭本设备的手机通知')
  } catch (error) {
    notify(`关闭失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    pushBusy.value = false
  }
}

async function sendTestPush() {
  pushBusy.value = true
  try {
    const result = await api<{ sent: number }>('/api/push/test', { method: 'POST' })
    notify(result.sent ? '测试通知已发送' : '没有可用的已订阅设备')
  } catch (error) {
    notify(`发送失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    pushBusy.value = false
  }
}

function sameInbox(left: Snapshot, right: Snapshot) {
  if (left.selectedConversationId !== right.selectedConversationId
      || left.filteredCount !== right.filteredCount || left.hasMoreMessages !== right.hasMoreMessages) return false
  if (left.connectors.length !== right.connectors.length
      || left.conversations.length !== right.conversations.length
      || left.messages.length !== right.messages.length
      || JSON.stringify(left.contacts) !== JSON.stringify(right.contacts)
      || left.members.join('\n') !== right.members.join('\n')) return false
  for (let index = 0; index < left.connectors.length; index += 1) {
    const a = left.connectors[index]
    const b = right.connectors[index]
    if (a.id !== b.id || a.accountLabel !== b.accountLabel || a.displayName !== b.displayName
        || a.channelLabel !== b.channelLabel || a.mode !== b.mode || a.state !== b.state
        || a.lastSeenAt !== b.lastSeenAt || a.statusError !== b.statusError
        || a.native !== b.native || a.nativeDesktop !== b.nativeDesktop
        || a.agentAccess !== b.agentAccess || a.providerSend !== b.providerSend || JSON.stringify(a.filter) !== JSON.stringify(b.filter)
        || a.activity?.id !== b.activity?.id
        || a.capabilities.length !== b.capabilities.length
        || a.capabilities.some((value, itemIndex) => value !== b.capabilities[itemIndex])) return false
  }
  for (let index = 0; index < left.conversations.length; index += 1) {
    const a = left.conversations[index]
    const b = right.conversations[index]
    if (a.id !== b.id || a.title !== b.title || a.avatarPath !== b.avatarPath || a.peerNumber !== b.peerNumber
        || a.avatarLabel !== b.avatarLabel || a.connectorId !== b.connectorId
        || a.connectorKind !== b.connectorKind || a.connectorChannelLabel !== b.connectorChannelLabel
        || a.conversationType !== b.conversationType
        || a.unreadCount !== b.unreadCount || a.lastMessagePreview !== b.lastMessagePreview
        || a.lastMessageAt !== b.lastMessageAt || a.placement !== b.placement
        || a.pinned !== b.pinned || a.muted !== b.muted || a.connectorState !== b.connectorState
        || a.capabilities.length !== b.capabilities.length
        || a.capabilities.some((value, itemIndex) => value !== b.capabilities[itemIndex])) return false
  }
  for (let index = 0; index < left.messages.length; index += 1) {
    const a = left.messages[index]
    const b = right.messages[index]
    if (a.id !== b.id || a.conversationId !== b.conversationId || a.direction !== b.direction
        || a.senderName !== b.senderName
        || a.senderAvatarPath !== b.senderAvatarPath || a.localMedia !== b.localMedia
        || a.body !== b.body || a.contentType !== b.contentType || a.occurredAt !== b.occurredAt
        || a.deliveryState !== b.deliveryState || a.sendError !== b.sendError || a.queueClass !== b.queueClass
        || a.authorRole !== b.authorRole || a.agentRead !== b.agentRead
        || a.recallable !== b.recallable || a.recallUntil !== b.recallUntil || a.recallError !== b.recallError
        || a.reply?.sourceText !== b.reply?.sourceText
        || a.reply?.sourceTextTruncated !== b.reply?.sourceTextTruncated
        || a.reply?.sourceExpired !== b.reply?.sourceExpired
        || a.attachments.length !== b.attachments.length) return false
    for (let attachmentIndex = 0; attachmentIndex < a.attachments.length; attachmentIndex += 1) {
      const file = a.attachments[attachmentIndex]
      const nextFile = b.attachments[attachmentIndex]
      if (file.id !== nextFile.id || file.fileName !== nextFile.fileName
          || file.mimeType !== nextFile.mimeType || file.sizeBytes !== nextFile.sizeBytes
          || file.downloadable !== nextFile.downloadable
          || file.presentation !== nextFile.presentation) return false
    }
  }
  return true
}

function cancelInboxRead() {
  if (inboxTimeout !== undefined) window.clearTimeout(inboxTimeout)
  inboxTimeout = undefined
  inboxReads.cancel()
  returningToLatest = false
}

// An open chat counts as read: its unread badge clears here and stays clear until new messages arrive.
function markSelectedRead(body: Snapshot) {
  if (document.hidden || !displayed() || (!mobileThread.value && window.matchMedia('(max-width: 820px)').matches)) return
  const open = body.conversations.find((item) => item.id === body.selectedConversationId)
  if (!open || !(open.unreadCount > 0)) return
  open.unreadCount = 0
  void api(`/api/conversations/${encodeURIComponent(open.id)}/read`, { method: 'POST' }).catch(() => {})
}

async function load(conversationId = selectedId.value, silent = false, forceScrollToBottom = false) {
  if (document.hidden || !navigator.onLine) {
    if (!silent) detailLoading.value = false
    loading.value = false
    return
  }
  cancelInboxRead()
  const request = inboxReads.begin(conversationId)
  returningToLatest = forceScrollToBottom
  let timedOut = false
  inboxTimeout = window.setTimeout(() => {
    timedOut = true
    request.controller.abort()
  }, 20_000)
  if (!silent) detailLoading.value = Boolean(conversationId)
  const query = new URLSearchParams({ refresh: String(Date.now()) })
  if (conversationId) query.set('conversationId', conversationId)
  if (!unscopedConversationId || unscopedConversationId !== conversationId) query.set('channel', conversationView.value)
  if (selectedContactId.value) query.set('contactId', selectedContactId.value)
  if (smsSourceId.value) query.set('connectorId', smsSourceId.value)
  try {
    const body = await api<Snapshot & { deploymentId?: string }>(`/api/inbox?${query}`, { signal: request.controller.signal })
    if (!inboxReads.isCurrent(request, selectedId.value)) return
    deploymentId ??= body.deploymentId
    if (body.deploymentId && body.deploymentId !== deploymentId) refreshReason.value = '刷新到新版'
    let reloadConversationId = ''
    body.contacts ??= []
    if (request.conversationId && request.conversationId === unscopedConversationId) {
      unscopedConversationId = ''
      const direct = body.conversations.find((item) => item.id === request.conversationId)
      if (direct) {
        const view = conversationViewFor(direct.connectorKind)
        if (view === 'mail') {
          openTerminal({ view, conversation: direct.id }, { history: false })
        } else if (view !== conversationView.value) {
          openTerminal({ view, conversation: direct.id, messageId: pendingMessageFocus.value || undefined }, { history: false })
          return
        }
      }
    }
    const waitForSelection = conversationView.value === 'sms' && !conversationId && (unreadOnly.value || conversationSearch.value.trim())
    const scope = waitForSelection ? [] : body.conversations.filter(inConversationScope)
    if (!scope.some((item) => item.id === body.selectedConversationId)) {
      body.selectedConversationId = scope[0]?.id || null
      reloadConversationId = body.selectedConversationId || ''
      body.messages = []
      body.members = []
      body.hasMoreMessages = false
    }
    if (selectedContactId.value) {
      const contact = body.contacts.find((item) => item.id === selectedContactId.value)
      if (!contact?.conversationIds.includes(body.selectedConversationId || '')) {
        const candidates = scope.filter((item) => contact?.conversationIds.includes(item.id))
        const member = candidates.find((item) => item.id === contact?.defaultConversationId) || candidates[0]
        if (!member) selectedContactId.value = ''
        else body.selectedConversationId = member.id
        reloadConversationId = body.selectedConversationId || ''
        body.messages = []
        body.members = []
        body.hasMoreMessages = false
      }
    } else if (!conversationListPath.value.length && body.selectedConversationId) {
      const owner = body.contacts.find((item) => item.conversationIds.includes(body.selectedConversationId || ''))
      if (owner) {
        selectedContactId.value = owner.id
        reloadConversationId = body.selectedConversationId
        body.messages = []
        body.members = []
        body.hasMoreMessages = false
      }
    }
    if (conversationListPath.value.length) {
      const scopedConversations = filterConversations(
        aggregateContacts(scope, body.contacts), conversationFilterOptions(),
      )
      const listModel = buildConversationListModel(scopedConversations, {
        path: conversationListPath.value,
        scopeKinds: folderScopeKinds.value,
        selectedId: selectionKey.value,
      })
      const selection = resolveConversationSelection(listModel.selectionConversations, selectionKey.value)
      const selectedConversationId = selection.action === 'keep'
        ? selectedId.value
        : selection.action === 'select' ? selection.conversation?.id || '' : ''
      body.selectedConversationId = selectedConversationId
      reloadConversationId = selectedConversationId && selectedConversationId !== request.conversationId
        ? selectedConversationId : ''
      if (reloadConversationId || !selectedConversationId) { body.messages = []; body.members = [] }
    }
    const priorSelectedId = selectedId.value
    const nextSelectedId = body.selectedConversationId || ''
    const selectionChanged = nextSelectedId !== priorSelectedId
    if (selectionChanged) {
      storeComposer()
      selectedId.value = nextSelectedId
      restoreComposer(nextSelectedId)
    }
    const scopeKey = threadKey(nextSelectedId)
    timelineRevision.value = body.hasMoreMessages ? `${body.timelineRevision}|${body.messages.at(-1)?.id}` : ''
    if (forceScrollToBottom && !selectionChanged) clearThreadLocation(nextSelectedId)
    const priorMessages = snapshot.value.messages
    const sameThread = threadScopeKey === scopeKey && priorMessages.length > 0 && body.messages.length > 0
    const refreshing = sameThread && !historicalThread.value
    const overlap = refreshing ? priorMessages.findIndex((message) => message.id === body.messages[0].id) : -1
    const disconnected = refreshing && overlap < 0 && !body.messages.some((message) => message.id === priorMessages.at(-1)?.id)
    if (disconnected && !forceScrollToBottom && !threadVirtualizer.value.isAtEnd()) historicalThread.value = true
    if (historicalThread.value && (selectionChanged || threadScopeKey !== scopeKey)) clearThreadLocation()
    if (historicalThread.value) {
      body.messages = priorMessages
      body.hasMoreMessages = snapshot.value.hasMoreMessages
    } else if (overlap > 0) {
      body.messages = [...priorMessages.slice(0, overlap), ...body.messages]
      body.hasMoreMessages = snapshot.value.hasMoreMessages
    } else if (threadScopeKey !== scopeKey || priorMessages[0]?.id !== body.messages[0]?.id) {
      resetHistory()
    }
    if (mediaSizes.size) {
      const files = new Set(body.messages.flatMap(message => message.attachments.map(file => file.id)))
      for (const message of acceptedMessages.value.values()) {
        for (const file of message.attachments) files.add(file.id)
      }
      for (const id of mediaSizes.keys()) if (!files.has(id)) mediaSizes.delete(id)
    }
    if (body.messages.some((message) => acceptedMessages.value.has(message.id))) {
      const pending = new Map(acceptedMessages.value)
      for (const message of body.messages) pending.delete(message.id)
      acceptedMessages.value = pending
    }
    advanceAvatarRetries(body.conversations, body.messages)
    if (!overlayPane.value && !nativeViewActive.value && !reloadConversationId && !historicalThread.value) markSelectedRead(body)
    if (threadScopeKey === scopeKey && sameInbox(snapshot.value, body)) {
      if (reloadConversationId) return load(reloadConversationId, true)
      if (pendingMessageFocus.value) void focusThreadMessage(pendingMessageFocus.value)
      return
    }
    snapshot.value = body
    threadScopeKey = scopeKey
    await nextTick()
    if (!inboxReads.isActive(request)) return
    if (reloadConversationId) {
      return load(reloadConversationId, true)
    }
    if (pendingMessageFocus.value) {
      void focusThreadMessage(pendingMessageFocus.value)
      return
    }
    if (!historicalThread.value && (!sameThread || disconnected || selectionChanged || forceScrollToBottom)) {
      historyPrefetchReady = false
      threadVirtualizer.value.scrollToEnd()
    }
    if (!historyPrefetchReady) resumeHistoryPrefetch()
  } catch (error) {
    if (timedOut) throw new Error('加载超时，请稍后重试')
    throw error
  } finally {
    const ownsRequest = inboxReads.isCurrent(request, request.conversationId)
    if (ownsRequest) {
      if (inboxTimeout !== undefined) window.clearTimeout(inboxTimeout)
      inboxTimeout = undefined
      inboxReads.finish(request)
      returningToLatest = false
      loading.value = false
      detailLoading.value = false
    }
  }
}

type HistoryDirection = 'before' | 'after'

function threadKey(conversationId: string) {
  return [conversationView.value, smsSourceId.value, selectedContactId.value, conversationId].join('|')
}

function threadQuery() {
  const params = new URLSearchParams({ conversationId: selectedId.value, channel: conversationView.value })
  if (selectedContactId.value) params.set('contactId', selectedContactId.value)
  if (smsSourceId.value) params.set('connectorId', smsSourceId.value)
  return params
}

async function loadHistory(direction: HistoryDirection) {
  const older = direction === 'before'
  const edge = () => snapshot.value.messages.at(older ? 0 : -1)?.id
  const cursor = edge()
  if (!cursor || historyRequest || aroundRequest || document.hidden || !navigator.onLine) return
  if (older ? !snapshot.value.hasMoreMessages : !historicalThread.value) return
  const request = new AbortController()
  const scope = threadScopeKey
  if (scope !== threadKey(selectedId.value)) return
  const current = () => historyRequest === request && threadScopeKey === scope && edge() === cursor
  const query = threadQuery()
  query.set(direction, cursor)
  historyRequest = request
  historyError.value = null
  try {
    const page = await api<{ messages: Message[]; hasMore: boolean }>('/api/messages?' + query, { signal: request.signal })
    if (!current()) return
    const messages = snapshot.value.messages
    const known = new Set(messages.map((message) => message.id))
    const added = page.messages.filter((message) => !known.has(message.id))
    if (older && added.length && threadVirtualizer.value.range?.startIndex === 0) {
      // A sender header already on screen must not collapse into the preceding group.
      visibleGroupStarts.add(cursor)
      // The date occupies space above the old first message, even when scrollTop is zero.
      threadVirtualizer.value.shouldAdjustScrollPositionOnItemSizeChange = (item, _, list) =>
        item.index < added.length || item.end <= (list.scrollOffset ?? 0)
    }
    const more = page.hasMore && added.length > 0
    snapshot.value = {
      ...snapshot.value,
      messages: older ? [...added, ...messages] : [...messages, ...added],
      hasMoreMessages: older ? more : snapshot.value.hasMoreMessages,
    }
    await nextTick()
    if (!older && !more && historyRequest === request) historicalThread.value = false
  } catch {
    if (current()) historyError.value = direction
  } finally {
    if (historyRequest === request) {
      historyRequest = undefined
      if (!historyError.value) resumeHistoryPrefetch()
    }
  }
}

function prefetchHistory() {
  if (!historyPrefetchReady || historyError.value || historyRequest || aroundRequest) return
  const range = threadVirtualizer.value.range
  if (!range || !messageScrollEl.value?.clientHeight) return
  if (range.startIndex <= HISTORY_PREFETCH_DISTANCE && snapshot.value.hasMoreMessages) {
    void loadHistory('before')
  } else if (historicalThread.value && range.endIndex >= threadEntries.value.length - 1 - HISTORY_PREFETCH_DISTANCE) {
    void loadHistory('after')
  }
}

function resumeHistoryPrefetch() {
  const generation = historyGeneration
  window.requestAnimationFrame(() => {
    if (generation !== historyGeneration) return
    historyPrefetchReady = true
    prefetchHistory()
  })
}

watch(
  () => [threadVirtualizer.value.range?.startIndex, threadVirtualizer.value.range?.endIndex],
  prefetchHistory,
  { flush: 'post' },
)

function clearThreadLocation(nextConversation?: string) {
  if (nextConversation !== undefined) {
    const route = routeFromUrl()
    if (route.conversation || route.messageId) {
      writeTerminalRoute({ view: conversationView.value, conversation: nextConversation, q: route.q })
    }
  }
  resetHistory()
  threadScopeKey = ''
  pendingMessageFocus.value = ''
  focusedMessageId.value = ''
  historicalThread.value = false
  aroundRequest?.abort()
  aroundRequest = undefined
}

async function focusThreadMessage(messageId: string) {
  if (!messageId || !selectedId.value || overlayPane.value) return
  if (returningToLatest) cancelInboxRead()
  pendingMessageFocus.value = ''
  const selection = selectedId.value
  const contact = selectedContactId.value
  releaseReadingAnchor()
  mobileThread.value = true
  aroundRequest?.abort()
  aroundRequest = undefined
  historyRequest?.abort()
  historyRequest = undefined
  if (!snapshot.value.messages.some((message) => message.id === messageId)) {
    const request = new AbortController()
    aroundRequest = request
    const params = threadQuery()
    params.set('around', messageId)
    try {
      const page = await api<{ messages: Message[], hasMore: boolean, hasNewer: boolean }>(
        '/api/messages?' + params, { signal: request.signal },
      )
      if (aroundRequest !== request || selectedId.value !== selection || selectedContactId.value !== contact) return
      if (!page.messages.some((message) => message.id === messageId)) {
        notify('这条消息已无法定位')
        return false
      }
      resetHistory()
      historicalThread.value = page.hasNewer
      snapshot.value = { ...snapshot.value, messages: page.messages, hasMoreMessages: page.hasMore }
    } catch {
      if (request.signal.aborted) return
      notify('这条消息已无法定位')
      return false
    } finally {
      if (aroundRequest === request) {
        aroundRequest = undefined
        resumeHistoryPrefetch()
      }
    }
  } else if (!historyPrefetchReady) resumeHistoryPrefetch()
  focusedMessageId.value = messageId
  await nextTick()
  const index = threadEntries.value.findIndex((entry) => entry.key === messageId)
  if (index >= 0 && focusedMessageId.value === messageId && selectedId.value === selection && selectedContactId.value === contact) {
    threadVirtualizer.value.scrollToIndex(index, { align: 'start' })
    return true
  }
}

function backToLatest() {
  if (returningToLatest) return
  aroundRequest?.abort()
  aroundRequest = undefined
  if (!historicalThread.value) {
    focusedMessageId.value = ''
    const route = routeFromUrl()
    if (route.messageId) writeTerminalRoute({ view: conversationView.value, conversation: selectedId.value, q: route.q })
    releaseReadingAnchor()
    threadVirtualizer.value.scrollToEnd()
    return
  }
  void load(selectedId.value, true, true).catch((error) => {
    if (error?.name !== 'AbortError') notify('最新消息加载失败')
  })
}

async function selectConversation(conversation: Conversation, openMobileThread = true, contactId = '') {
  clearThreadLocation(conversation.id)
  conversationFilesOpen.value = false
  const folder = contactId ? null : conversationFolderOf(conversation)
  if (folder && folderScopeKinds.value.includes(folder.scopeKind) && !conversationListPath.value.length) {
    conversationListPath.value = enterConversationListFolder([], folder.id)
  }
  cancelInboxRead()
  storeComposer()
  selectedContactId.value = contactId
  contactPanel.value = ''
  selectedId.value = conversation.id
  restoreComposer(conversation.id)
  mobileThread.value = openMobileThread
  showInstances.value = false
  showInfoStream()
  mediaSizes.clear()
  detailLoading.value = true
  snapshot.value.messages = []
  snapshot.value.hasMoreMessages = false
  try {
    await load(conversation.id)
  } catch (error) {
    if (selectedId.value === conversation.id && !(error instanceof DOMException && error.name === 'AbortError')) {
      notify(`详情加载失败：${error instanceof Error ? error.message : String(error)}`)
    }
  }
}

async function refreshNow() {
  if (manualRefreshing.value) return
  manualRefreshing.value = true
  try {
    await load(selectedId.value)
  } catch (error) {
    if (!(error instanceof DOMException && error.name === 'AbortError')) {
      notify(`刷新失败：${error instanceof Error ? error.message : String(error)}`)
    }
  } finally {
    manualRefreshing.value = false
  }
}

function showNextConversationPage() {
  conversationPage.value = nextConversationPage(conversationPage.value, displayedConversations.value.length)
}

function showPreviousConversationPage() {
  conversationPage.value = previousConversationPage(conversationPage.value)
}

function selectListItem(item: Conversation, openMobileThread = true) {
  const contact = item.contactId ? snapshot.value.contacts.find((entry) => entry.id === item.contactId) : null
  if (!contact) return selectConversation(item, openMobileThread)
  const members = item.members ?? []
  const target = (selectedContactId.value === contact.id && members.find((member) => member.id === selectedId.value))
    || members.find((member) => member.id === contact.defaultConversationId) || members[0]
  return selectConversation(target, openMobileThread, contact.id)
}

function selectConversationById(conversationId: string) {
  const item = listItems.value.find((entry) => entry.id === conversationId)
  if (!item) return
  showInfoStream()
  void selectListItem(item)
}

function isRowActive(row: ConversationListItem) {
  return row.contactId ? selectedContactId.value === row.contactId : !selectedContactId.value && selectedId.value === row.id
}

function selectFilter(id: string, connectorId = '') {
  const connector = snapshot.value.connectors.find((item) => item.id === connectorId)
  const view = connector ? conversationViewFor(connector.kind) : conversationView.value
  if (view !== activeView.value) {
    openTerminal({ view })
    if (view === 'mail') return
  }
  const sourceChanged = view === 'sms' && connectorId !== smsSourceId.value
  conversationListPath.value = []
  activeFilter.value = view === 'sms' && connectorId ? 'sms' : id
  activeConnectorId.value = connectorId
  showInstances.value = false
  mobileThread.value = false
  showInfoStream()
  const choices = conversationListModel.value.selectionConversations
  if (!sourceChanged) return applyConversationSelection(choices)
  const current = choices.find((item) => item.id === selectionKey.value) || choices[0]
  if (current) {
    void selectListItem(current, false)
  } else {
    setConversationSelection('')
    void refreshNow()
  }
}

function enterListFolder(folderId: string) {
  if (!canEnterConversationListFolder(conversationListPath.value)) return
  conversationListPath.value = enterConversationListFolder(conversationListPath.value, folderId)
  mobileThread.value = false
  applyConversationSelection(conversationListModel.value.selectionConversations)
}

function navigateConversationListTo(level: number) {
  const targetLength = Math.max(0, Math.min(MAX_CONVERSATION_LIST_LEVELS - 1, Math.floor(level) - 1))
  conversationListPath.value = conversationListPath.value.slice(0, targetLength)
  applyConversationSelection(conversationListModel.value.selectionConversations)
}

function applyConversationSelection(conversations: Conversation[]) {
  const selection = resolveConversationSelection(conversations, selectionKey.value)
  if (selection.action === 'select' && selection.conversation) {
    void selectListItem(selection.conversation, false)
  } else if (selection.action === 'clear') {
    storeComposer()
    cancelInboxRead()
    clearThreadLocation()
    selectedContactId.value = ''
    selectedId.value = ''
    restoreComposer('')
    snapshot.value.messages = []
    snapshot.value.hasMoreMessages = false
    detailLoading.value = false
  }
}

function showConnectorManagement() {
  showInstances.value = true
  showFiltered.value = false
}

const FILTER_RULE_LABELS: Record<string, string> = {
  link_drop: '仅含链接',
  spam_keywords: '垃圾关键词',
  custom_sender: '发件人含',
  custom_body: '正文含',
  custom_regex: '正则',
}

const FILTER_ERRORS: Record<string, string> = {
  invalid_filter_rule: '规则无效：正则有误、过长或存在回溯风险',
  invalid_filter_allowlist: '白名单无效',
}

function filterRuleLabel(message: FilteredMessage) {
  const label = FILTER_RULE_LABELS[message.rule] || '已过滤'
  return message.rule === 'link_drop' || !message.detail ? label : `${label}：${message.detail}`
}

function seedFilterDraft(settings: FilterSettings): FilterDraft {
  return {
    enabled: settings.enabled,
    linkDrop: settings.linkDrop,
    spamKeywords: settings.spamKeywords,
    customRules: settings.customRules.map((rule) => ({ ...rule })),
    allowlistText: settings.allowlist.join('\n'),
    dirty: false,
  }
}

watch(() => snapshot.value.connectors, (connectors) => {
  for (const connector of connectors) {
    const draft = filterDrafts.value[connector.id]
    if (!draft || !draft.dirty) filterDrafts.value[connector.id] = seedFilterDraft(connector.filter)
  }
}, { immediate: true })

async function saveConnectorSettings(connector: Connector, patch: { agentAccess?: AgentAccess, providerSend?: ProviderSend, filter?: FilterSettings }) {
  try {
    await api(`/api/connectors/${encodeURIComponent(connector.id)}/settings`, {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(patch),
    })
    return true
  } catch (error) {
    const code = error instanceof Error ? error.message : String(error)
    notify(`保存失败：${FILTER_ERRORS[code] || code}`)
    return false
  }
}

async function setAgentAccess(connector: Connector, event: Event) {
  const agentAccess = (event.target as HTMLSelectElement).value as AgentAccess
  if (await saveConnectorSettings(connector, { agentAccess })) await refreshNow()
  else (event.target as HTMLSelectElement).value = connector.agentAccess
}

async function setProviderSend(connector: Connector, event: Event) {
  const providerSend = (event.target as HTMLSelectElement).value as ProviderSend
  if (await saveConnectorSettings(connector, { providerSend })) await refreshNow()
  else (event.target as HTMLSelectElement).value = connector.providerSend
}

async function setAlwaysQuiet(connector: Connector, event: Event) {
  const input = event.target as HTMLInputElement
  const filter = { ...connector.filter, alwaysQuiet: input.checked }
  if (await saveConnectorSettings(connector, { filter })) await refreshNow()
  else input.checked = connector.filter.alwaysQuiet
}

const markingAllRead = ref(false)

async function markAllRead() {
  if (markingAllRead.value) return
  const ids = [...new Set(conversationListModel.value.scopeConversations.flatMap((item) =>
    item.members ? item.members.map((member) => member.id) : [item.id]))]
  if (!ids.length) return
  markingAllRead.value = true
  try {
    for (let index = 0; index < ids.length; index += 50) {
      await api('/api/conversations/read-all', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ conversationIds: ids.slice(index, index + 50) }),
      })
    }
    await refreshNow()
  } catch (error) {
    notify(`操作失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    markingAllRead.value = false
  }
}

function addFilterRule(draft: FilterDraft) {
  draft.customRules.push({ type: 'body', pattern: '' })
  draft.dirty = true
}

function removeFilterRule(draft: FilterDraft, index: number) {
  draft.customRules.splice(index, 1)
  draft.dirty = true
}

async function saveFilter(connector: Connector) {
  const draft = filterDrafts.value[connector.id]
  if (!draft) return
  const filter: FilterSettings = {
    enabled: draft.enabled,
    linkDrop: draft.linkDrop,
    spamKeywords: draft.spamKeywords,
    alwaysQuiet: connector.filter.alwaysQuiet,
    customRules: draft.customRules
      .map((rule) => ({ type: rule.type, pattern: rule.pattern.trim() }))
      .filter((rule) => rule.pattern),
    allowlist: draft.allowlistText.split('\n').map((line) => line.trim()).filter(Boolean),
  }
  if (!await saveConnectorSettings(connector, { filter })) return
  draft.dirty = false
  notify('已保存')
  await refreshNow()
}

async function loadFiltered() {
  filteredLoading.value = true
  try {
    const body = await api<{ messages: FilteredMessage[] }>('/api/filtered')
    filteredMessages.value = body.messages
  } catch (error) {
    notify(`加载失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    filteredLoading.value = false
  }
}

function showFilteredView() {
  showInstances.value = false
  showFiltered.value = true
  void loadFiltered()
}

function parentMessage(message: { type: string, view?: TerminalView, connectorId?: string, unread?: Record<TerminalView, number> }) {
  if (embedded) window.parent.postMessage(message, location.origin)
}

watch(smsSourceId, (connectorId) => {
  newSmsOpen.value = false
  newSmsConnector.value = ''
  if (conversationView.value !== 'sms') return
  if (embedded) return parentMessage({ type: 'sms-source', connectorId })
  const url = new URL(location.href)
  if ((url.searchParams.get('connectorId') || '') === connectorId) return
  if (connectorId) url.searchParams.set('connectorId', connectorId)
  else url.searchParams.delete('connectorId')
  url.searchParams.delete('conversation')
  url.searchParams.delete('messageId')
  history.replaceState(history.state, '', url)
})

function routeFromUrl(): TerminalRoute {
  const params = new URLSearchParams(location.search)
  const view = params.get('view')
  return {
    view: standaloneMail || params.has('mailMessage') ? 'mail' : isTerminalView(view) ? view : 'chat',
    connectorId: view === 'sms' ? params.get('connectorId') || '' : undefined,
    conversation: params.get('conversation') || undefined,
    mailMessage: params.get('mailMessage') || undefined,
    messageId: params.get('messageId') || undefined,
    q: params.get('q') || undefined,
  }
}

function writeTerminalRoute(route: TerminalRoute) {
  if (standaloneMail || window.parent !== window) return
  const url = new URL(location.href)
  for (const [key, value] of Object.entries({
    view: route.view, conversation: route.conversation, mailMessage: route.mailMessage, messageId: route.messageId, q: route.q,
    connectorId: route.view === 'sms' ? route.connectorId ?? smsSourceId.value : undefined,
  })) {
    if (value) url.searchParams.set(key, value)
    else url.searchParams.delete(key)
  }
  if (url.href !== location.href) history.pushState(history.state, '', url)
}

function setConversationSelection(conversationId: string, contactId = '', mobile = false) {
  clearThreadLocation()
  cancelInboxRead()
  storeComposer()
  selectedId.value = conversationId
  selectedContactId.value = contactId
  restoreComposer(conversationId)
  mobileThread.value = mobile
  contactPanel.value = ''
  snapshot.value.messages = []
  snapshot.value.hasMoreMessages = false
  snapshot.value.members = []
}

function setConversationView(view: ConversationView) {
  if (conversationView.value === view) return
  conversationPositions.set(conversationView.value, {
    id: selectedId.value, contactId: selectedContactId.value, filter: activeFilter.value,
    connectorId: activeConnectorId.value, path: conversationListPath.value,
    query: conversationSearch.value, unread: unreadOnly.value, mobile: mobileThread.value,
  })
  conversationView.value = view
  const position = conversationPositions.get(view)
  activeFilter.value = position?.filter || 'all'
  activeConnectorId.value = position?.connectorId || ''
  conversationListPath.value = position?.path || []
  conversationSearch.value = position?.query || ''
  unreadOnly.value = position?.unread ?? false
  setConversationSelection(position?.id || '', position?.contactId, position?.mobile)
}

function openTerminal(route: TerminalRoute, { history = true, inferConversation = false } = {}) {
  showInstances.value = false
  showFiltered.value = false
  searchOpen.value = ''
  conversationFilesOpen.value = false
  if (standaloneMail && route.view !== 'mail') {
    const url = new URL(appPath('/app'), location.origin)
    url.searchParams.set('view', route.view)
    if (route.view === 'sms' && route.connectorId) url.searchParams.set('connectorId', route.connectorId)
    if (route.conversation) url.searchParams.set('conversation', route.conversation)
    if (route.messageId) url.searchParams.set('messageId', route.messageId)
    if (route.q) url.searchParams.set('q', route.q)
    location.assign(url)
    return
  }
  if (history) writeTerminalRoute(route)
  const previousView = activeView.value
  activeView.value = route.view
  if (route.view === 'mail') {
    mailMounted.value = true
    if (route.conversation !== undefined || route.mailMessage !== undefined || route.q !== undefined) {
      mailRoute.value = { conversationId: route.conversation || '', messageId: route.mailMessage || '', query: route.q || '' }
    }
  } else {
    const scopeChanged = conversationView.value !== route.view
    if (route.conversation && !route.messageId && (focusedMessageId.value || historicalThread.value)) clearThreadLocation()
    showInfoStream()
    setConversationView(route.view)
    const destination = route.view === 'sms' ? route.connectorId || '' : ''
    const sourceChanged = route.view === 'sms' && destination !== smsSourceId.value
    if (route.q !== undefined || route.conversation || sourceChanged) conversationSearch.value = route.q || ''
    if (sourceChanged || route.conversation) {
      activeFilter.value = destination ? 'sms' : 'all'
      activeConnectorId.value = destination
      conversationListPath.value = []
      unreadOnly.value = false
      if (sourceChanged) setConversationSelection('')
    }
    if (route.conversation) {
      unscopedConversationId = inferConversation ? route.conversation : ''
      if (route.conversation !== selectedId.value || scopeChanged || snapshot.value.selectedConversationId !== route.conversation) {
        setConversationSelection(route.conversation, '', true)
      } else {
        mobileThread.value = true
      }
    }
    if (route.messageId && !inferConversation && route.conversation === selectedId.value && snapshot.value.messages.length) {
      void focusThreadMessage(route.messageId)
    } else if (scopeChanged || sourceChanged || route.conversation) {
      pendingMessageFocus.value = route.messageId || ''
      void load(selectedId.value).catch((error) => {
        if (!(error instanceof DOMException && error.name === 'AbortError')) notify('会话加载失败')
      })
    } else if (previousView === 'mail' && mobileThread.value) {
      nextTick(() => threadVirtualizer.value.scrollToEnd())
    }
  }
  if (activeView.value !== previousView) parentMessage({ type: 'terminal-view', view: activeView.value })
}

function onTerminalMessage(event: MessageEvent) {
  if (event.source !== window.parent || event.origin !== location.origin || window.parent === window) return
  const data = event.data
  if (data?.type !== 'terminal-open' || !isTerminalView(data.view)) return
  openTerminal({
    view: data.view,
    connectorId: typeof data.connectorId === 'string' ? data.connectorId : undefined,
    conversation: typeof data.conversation === 'string' ? data.conversation : undefined,
    mailMessage: typeof data.mailMessage === 'string' ? data.mailMessage : undefined,
    messageId: typeof data.messageId === 'string' ? data.messageId : undefined,
    q: typeof data.q === 'string' ? data.q : undefined,
  }, { history: false })
}

function onNotificationMessage(event: MessageEvent) {
  if (event.origin && event.origin !== location.origin) return
  const data = event.data
  if (data?.type === 'notification-open' && typeof data.mailMessage === 'string') {
    openTerminal({ view: 'mail', mailMessage: data.mailMessage })
    event.ports[0]?.postMessage('opened')
  } else if (data?.type === 'notification-open' && typeof data.conversation === 'string') {
    const kind = snapshot.value.conversations.find((item) => item.id === data.conversation)?.connectorKind
    parentMessage({ type: 'open-messages' })
    openTerminal({ view: kind ? conversationViewFor(kind) : 'chat', conversation: data.conversation }, { inferConversation: !kind })
    event.ports[0]?.postMessage('opened')
  }
}

function onTerminalPopState() {
  const route = routeFromUrl()
  openTerminal({ ...route, q: route.q ?? '', ...(route.view === 'mail' ? { mailMessage: route.mailMessage ?? '' } : {}) },
    { history: false, inferConversation: !new URLSearchParams(location.search).has('view') })
}

const CONTACT_ERRORS: Record<string, string> = {
  group_conversation_not_linkable: '群聊不能关联到联系人',
  conversation_already_linked: '该会话已关联到其他联系人',
  contact_conversation_limit: '联系人关联的会话已达上限',
  invalid_contact_name: '名称无效',
  contact_not_found: '联系人不存在',
}

const contactPanel = ref<'' | 'link' | 'manage'>('')
const linkTarget = ref('new')
const linkName = ref('')
const contactNameDraft = ref('')
const contactBusy = ref(false)
const deleteArmed = ref(false)
const suggestions = ref<ContactSuggestion[]>([])

const canLinkContact = computed(() => Boolean(selectedConversation.value)
  && !selectedContact.value && selectedConversation.value?.conversationType !== 'group')
const threadIdentity = computed(() => {
  const contact = selectedContact.value
  const conversation = selectedConversation.value
  if (!conversation) return null
  if (!contact) {
    return { title: conversation.title, label: conversation.avatarLabel || conversation.title,
      avatarPath: conversation.avatarPath, muted: Boolean(conversation.muted) }
  }
  const members = contactMembers.value
  return { title: contact.name, label: contact.name,
    avatarPath: members.find((member) => member.avatarPath)?.avatarPath ?? null,
    muted: members.length > 0 && members.every((member) => member.muted) }
})
const contactChannels = computed(() => [...new Set(contactMembers.value.map((member) => channelLabel(member)))])
const crossChannelMembers = computed(() => contactMembers.value.filter((member) =>
  conversationViewFor(member.connectorKind) !== conversationView.value,
))
const sendTargetOptions = computed(() => contactMembers.value.filter(inConversationScope).map((member) => ({
  id: member.id,
  label: `${channelLabel(member)} · ${connectorAccount(member.connectorId)}`,
})))
const composerName = computed(() => selectedContact.value
  ? `${selectedContact.value.name}（${channelLabel(selectedConversation.value)}）`
  : selectedConversation.value?.title ?? '')
const visibleSuggestions = computed(() => suggestions.value.flatMap((suggestion) => {
  const items = suggestion.conversationIds
    .map((id) => scopedConversations.value.find((item) => item.id === id) ?? mailConversations.value.find((item) => item.id === id))
    .filter((item): item is Conversation => Boolean(item))
  return items.some((item) => item.connectorKind !== 'email') ? [{ ...suggestion, items }] : []
}))

function openLinkedConversation(conversationId: string, view: TerminalView) {
  openTerminal({ view, conversation: conversationId })
}

async function linkMailContact(conversationId: string, contactId: string, name: string) {
  try {
    if (contactId === 'new') {
      await api('/api/contacts', postJson('POST', { conversationIds: [conversationId], name: name.trim() || undefined }))
    } else {
      await api('/api/contacts/' + encodeURIComponent(contactId) + '/conversations', postJson('POST', { conversationId }))
    }
    await load(selectedId.value, true)
  } catch (error) {
    throw new Error(contactErrorText(error))
  }
}

function sourceName(connector: Connector) {
  if (connector.phoneNumber) return `${connector.displayName} · ${connector.phoneNumber}`
  return connector.accountLabel || connector.displayName
}

function connectorAccount(connectorId: string) {
  const connector = snapshot.value.connectors.find((item) => item.id === connectorId)
  return connector ? sourceName(connector) : ''
}

function messageLineNumber(message: Message) {
  return smsConnectors.value.find((item) => item.id === message.connectorId)?.phoneNumber
}

async function copyNumber(number: string) {
  try {
    await navigator.clipboard.writeText(number)
    notify('已复制完整号码')
  } catch {
    notify('剪贴板不可用，请选择号码复制')
  }
}

function messageChannel(message: Message) {
  if (conversationView.value === 'sms') {
    const line = connectorAccount(message.connectorId || '') || message.accountLabel || message.channelLabel
    return (message.direction === 'inbound' ? '收至 ' : '发自 ') + (line || '未知线路')
  }
  const label = normalizeChannelLabel(message.channelLabel || '')
  return message.accountLabel ? `${label} · ${message.accountLabel}` : label
}

function contactErrorText(error: unknown) {
  const code = error instanceof Error ? error.message : String(error)
  return CONTACT_ERRORS[code] || code
}

function postJson(method: string, body?: unknown): RequestInit {
  return { method, headers: { 'content-type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) }
}

function openContactPanel() {
  if (contactPanel.value) {
    contactPanel.value = ''
    return
  }
  deleteArmed.value = false
  if (selectedContact.value) {
    contactNameDraft.value = selectedContact.value.name
    contactPanel.value = 'manage'
  } else {
    linkTarget.value = 'new'
    linkName.value = selectedConversation.value?.title ?? ''
    contactPanel.value = 'link'
  }
}

async function runContactAction(action: () => Promise<void>, done: string) {
  if (contactBusy.value) return
  contactBusy.value = true
  try {
    await action()
    notify(done)
    await load(selectedId.value, true, false)
  } catch (error) {
    if (!(error instanceof DOMException && error.name === 'AbortError')) notify(`操作失败：${contactErrorText(error)}`)
  } finally {
    contactBusy.value = false
  }
}

async function submitLink() {
  const conversationId = selectedId.value
  if (!conversationId) return
  await runContactAction(async () => {
    if (linkTarget.value === 'new') {
      const result = await api<{ contactId: string }>('/api/contacts',
        postJson('POST', { name: linkName.value.trim() || undefined, conversationIds: [conversationId] }))
      selectedContactId.value = result.contactId
    } else {
      await api(`/api/contacts/${encodeURIComponent(linkTarget.value)}/conversations`, postJson('POST', { conversationId }))
      selectedContactId.value = linkTarget.value
    }
    contactPanel.value = ''
  }, '已关联')
}

async function saveContactName() {
  const contact = selectedContact.value
  if (!contact) return
  await runContactAction(async () => {
    await api(`/api/contacts/${encodeURIComponent(contact.id)}`, postJson('PUT', { name: contactNameDraft.value }))
  }, '已保存')
}

async function unlinkConversation(conversationId: string) {
  const contact = selectedContact.value
  if (!contact) return
  await runContactAction(async () => {
    await api(`/api/contacts/${encodeURIComponent(contact.id)}/conversations/${encodeURIComponent(conversationId)}`,
      postJson('DELETE'))
  }, '已取消关联')
}

async function deleteContact() {
  const contact = selectedContact.value
  if (!contact) return
  if (!deleteArmed.value) {
    deleteArmed.value = true
    return
  }
  await runContactAction(async () => {
    await api(`/api/contacts/${encodeURIComponent(contact.id)}`, postJson('DELETE'))
    contactPanel.value = ''
  }, '已删除联系人，消息不受影响')
}

function chooseSendTarget(conversationId: string) {
  if (!selectedContactId.value || conversationId === selectedId.value
    || !sendTargetOptions.value.some((option) => option.id === conversationId)) return
  const carried = draft.value
  draft.value = ''
  storeComposer()
  selectedId.value = conversationId
  restoreComposer(conversationId)
  if (carried && !draft.value) draft.value = carried
  void load(conversationId, true).catch(() => {})
}

async function loadSuggestions() {
  try {
    suggestions.value = (await api<{ suggestions: ContactSuggestion[] }>('/api/contacts/suggestions')).suggestions
  } catch {
    suggestions.value = []
  }
}

async function confirmSuggestion(suggestion: ContactSuggestion) {
  await runContactAction(async () => {
    if (suggestion.contactId) {
      for (const conversationId of suggestion.conversationIds) {
        await api(`/api/contacts/${encodeURIComponent(suggestion.contactId)}/conversations`,
          postJson('POST', { conversationId }))
      }
    } else {
      await api('/api/contacts', postJson('POST', { name: suggestion.name, conversationIds: suggestion.conversationIds }))
    }
  }, '已关联')
}

async function dismissSuggestion(suggestion: ContactSuggestion) {
  suggestions.value = suggestions.value.filter((item) => item.key !== suggestion.key)
  try {
    await api('/api/contacts/suggestions/dismiss', postJson('POST', { key: suggestion.key }))
  } catch (error) {
    notify(`操作失败：${contactErrorText(error)}`)
    void loadSuggestions()
  }
}

watch(
  () => `${snapshot.value.conversations.length}:${snapshot.value.contacts.map((item) => `${item.id}${item.conversationIds.length}`).join(',')}`,
  () => { void loadSuggestions() },
)

const fetchingMessageIds = ref(new Set<string>())

function canFetchMedia(message: Message, kind: string) {
  if ((message.direction !== 'inbound' && !message.localMedia) || message.attachments.length) return false
  if (kind === 'voice' && !message.localMedia) return false
  if (!['image', 'sticker', 'file', 'voice'].includes(kind)) return false
  const conversation = snapshot.value.conversations.find((item) => item.id === message.conversationId)
  const connector = snapshot.value.connectors.find((item) => item.id === conversation?.connectorId)
  if (!conversation || connector?.mode !== 'device_relay' || !['online', 'busy'].includes(connector.state)) return false
  return conversation.capabilities.includes(kind === 'file' || kind === 'voice' ? 'receive_files' : 'receive_images')
}

type VoiceFetch = {
  commandId?: string
  state: 'pending' | 'leased' | 'failed' | 'completed'
  error?: string
  attachment?: Attachment
}

async function fetchVoice(id: string, signal: AbortSignal) {
  const path = `/api/messages/${encodeURIComponent(id)}/fetch-media`
  const findMessage = () => snapshot.value.messages.find((item) => item.id === id)
  const deadline = Date.now() + 60_000
  try {
    let result = await api<VoiceFetch>(`${path}?open=0`, { method: 'POST', signal })
    const commandId = result.commandId
    let delay = 450
    while (commandId && (result.state === 'pending' || result.state === 'leased')) {
      if (Date.now() >= deadline) throw new Error('timeout')
      await new Promise((resolve) => window.setTimeout(resolve, delay))
      delay = Math.min(2000, delay + 350)
      if (signal.aborted || findMessage()?.attachments.some(isAudio)) return
      result = await api<VoiceFetch>(`${path}?commandId=${encodeURIComponent(commandId)}`, { signal })
    }
    const current = findMessage()
    if (signal.aborted || !current || current.attachments.some(isAudio)) return
    if (result.state !== 'completed' || !result.attachment || !isAudio(result.attachment)) throw new Error(result.error)
    current.attachments.push(result.attachment)
    current.localMedia = false
  } catch (cause) {
    const code = cause instanceof Error ? cause.message : ''
    if (code === 'media_not_on_node') throw new Error('设备上没有这条录音')
    if (code === 'media_type_unknown' || code === 'voice_decode_failed') throw new Error('设备无法解码这条语音')
    if (code === 'timeout') throw new Error('取回超时，请稍后重试')
    throw new Error('取回失败，请重试')
  }
}

const retryingMessageIds = ref(new Set<string>())

async function retrySend(message: Message) {
  if (retryingMessageIds.value.has(message.id)) return
  retryingMessageIds.value = new Set([...retryingMessageIds.value, message.id])
  try {
    await api(`/api/messages/${encodeURIComponent(message.id)}/retry`, { method: 'POST' })
    await load(selectedId.value, true)
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    notify(reason === 'mention_identity_changed' ? '群成员身份已变化，请重新选择' : `重试失败：${reason}`)
  } finally {
    const next = new Set(retryingMessageIds.value)
    next.delete(message.id)
    retryingMessageIds.value = next
  }
}

async function fetchMedia(message: Message, quiet = false) {
  fetchingMessageIds.value = new Set([...fetchingMessageIds.value, message.id])
  try {
    await api(`/api/messages/${encodeURIComponent(message.id)}/fetch-media${quiet ? '?open=0' : ''}`, { method: 'POST' })
    if (!quiet) notify('已请求取回，完成后会出现在这条消息下')
    // A failed fetch leaves no trace in the thread, so the button comes back after the adapter's time limit.
    window.setTimeout(() => {
      const next = new Set(fetchingMessageIds.value)
      next.delete(message.id)
      fetchingMessageIds.value = next
    }, 200_000)
  } catch (error) {
    const code = error instanceof Error ? error.message : String(error)
    if (!quiet) notify(code === 'media_not_latest' ? '只能取回这个会话里最新的一张图片或最新的同名文件' : `取回失败：${code}`)
    const next = new Set(fetchingMessageIds.value)
    next.delete(message.id)
    fetchingMessageIds.value = next
  }
}

// Prefetch visible pictures and files once, leaving voice recordings for an explicit play or download.
const localMediaTried = new Set<string>()
const localMediaMessages = new WeakMap<Element, Message>()
const localMediaObserver = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver((entries) => {
  for (const item of entries) {
    const message = item.isIntersecting ? localMediaMessages.get(item.target) : undefined
    if (!message) continue
    localMediaObserver?.unobserve(item.target)
    if (!message.localMedia || localMediaTried.has(message.id)) continue
    if (!canFetchMedia(message, 'image') && !canFetchMedia(message, 'file')) continue
    localMediaTried.add(message.id)
    void fetchMedia(message, true)
  }
}, { rootMargin: '200px 0px' })

function watchLocalMedia(el: Element, message: Message | null) {
  if (!localMediaObserver) return
  localMediaObserver.unobserve(el)
  if (!message?.localMedia || localMediaTried.has(message.id)) return
  localMediaMessages.set(el, message)
  localMediaObserver.observe(el)
}

const vLocalMedia = {
  mounted: (el: Element, binding: { value: Message | null }) => watchLocalMedia(el, binding.value),
  updated: (el: Element, binding: { value: Message | null, oldValue: Message | null }) => {
    if (binding.value !== binding.oldValue) watchLocalMedia(el, binding.value)
  },
  unmounted: (el: Element) => localMediaObserver?.unobserve(el),
}

async function restoreFiltered(message: FilteredMessage, allowlist: boolean) {
  try {
    await api(`/api/messages/${encodeURIComponent(message.id)}/restore`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ allowlist }),
    })
    filteredMessages.value = filteredMessages.value.filter((item) => item.id !== message.id)
    notify(allowlist ? '已恢复并加入白名单' : '已恢复')
    await refreshNow()
  } catch (error) {
    notify(`恢复失败：${error instanceof Error ? error.message : String(error)}`)
  }
}

watch(() => snapshot.value.filteredCount, () => {
  if (showFiltered.value) void loadFiltered()
})

const VIEW_MODE_KEY = 'message-center:view-mode'
const NATIVE_DESKTOP_KEY = 'message-center:native-desktop'
const NAV_ORDER_KEY = 'message-center:nav-order'

function readStored(key: string) {
  try {
    return localStorage.getItem(key) || ''
  } catch {
    return ''
  }
}

function writeStored(key: string, value: string) {
  try {
    localStorage.setItem(key, value)
  } catch { /* storage unavailable */ }
}

const viewMode = ref<'info' | 'native'>(initialView === 'chat' && !initialConversationId && readStored(VIEW_MODE_KEY) === 'native' ? 'native' : 'info')
const nativeDesktopKey = ref(readStored(NATIVE_DESKTOP_KEY))

function readNavOrder() {
  try {
    const parsed = JSON.parse(readStored(NAV_ORDER_KEY))
    return Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === 'string') : []
  } catch {
    return []
  }
}

type NavItem = (typeof navItems.value)[number]

const navOrder = ref<string[]>(readNavOrder())
const navDrag = ref<NavItem | null>(null)
const navDrop = ref<{ key: string, after: boolean } | null>(null)

function navKey(item: NavItem) {
  return item.members[0] ?? item.id
}

function moveNavItem(item: NavItem, target: NavItem, after: boolean) {
  if (item === target || !item.members.length || !target.members.length) return
  const remaining = orderedFilters.value.slice(1).map((filter) => filter.connectorId)
    .filter((id) => !item.members.includes(id))
  const anchor = after ? target.members[target.members.length - 1] : target.members[0]
  const at = remaining.indexOf(anchor)
  if (at < 0) return
  remaining.splice(after ? at + 1 : at, 0, ...item.members)
  navOrder.value = remaining
  writeStored(NAV_ORDER_KEY, JSON.stringify(remaining))
}

function onNavDragStart(event: DragEvent, item: NavItem) {
  navDrag.value = item
  if (!event.dataTransfer) return
  event.dataTransfer.effectAllowed = 'move'
  event.dataTransfer.setData('text/plain', navKey(item))
}

function onNavDragOver(event: DragEvent, item: NavItem) {
  if (!navDrag.value || !item.members.length) return
  event.preventDefault()
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  navDrop.value = { key: navKey(item), after: event.clientX > rect.left + rect.width / 2 }
}

function onNavDrop(event: DragEvent, item: NavItem) {
  event.preventDefault()
  if (navDrag.value && navDrop.value) moveNavItem(navDrag.value, item, navDrop.value.after)
  onNavDragEnd()
}

function onNavDragEnd() {
  navDrag.value = null
  navDrop.value = null
}

const navTouching = ref(false)
let navPress: { item: NavItem, x: number, y: number, timer: number } | null = null
let navSuppressClick = false

const blockTouchScroll = (event: TouchEvent) => event.preventDefault()

function endNavTouch() {
  if (navPress) window.clearTimeout(navPress.timer)
  navPress = null
  document.removeEventListener('touchmove', blockTouchScroll)
  navTouching.value = false
  onNavDragEnd()
}

function onNavPointerDown(event: PointerEvent, item: NavItem) {
  if (event.pointerType === 'mouse' || !item.members.length) return
  const target = event.currentTarget as HTMLElement
  const pointerId = event.pointerId
  endNavTouch()
  navPress = {
    item, x: event.clientX, y: event.clientY,
    timer: window.setTimeout(() => {
      navTouching.value = true
      navDrag.value = item
      target.setPointerCapture(pointerId)
      document.addEventListener('touchmove', blockTouchScroll, { passive: false })
    }, 350),
  }
}

function onNavPointerMove(event: PointerEvent) {
  if (!navPress) return
  if (!navTouching.value) {
    if (Math.hypot(event.clientX - navPress.x, event.clientY - navPress.y) > 8) endNavTouch()
    return
  }
  const over = document.elementFromPoint(event.clientX, event.clientY)?.closest<HTMLElement>('.nav-item[data-nav-key]')
  const target = over && navItems.value.find((item) => item.members.length && navKey(item) === over.dataset.navKey)
  if (!over || !target) {
    navDrop.value = null
    return
  }
  const rect = over.getBoundingClientRect()
  navDrop.value = { key: navKey(target), after: event.clientX > rect.left + rect.width / 2 }
}

function onNavPointerUp() {
  if (navTouching.value && navPress && navDrop.value) {
    const target = navItems.value.find((item) => item.members.length && navKey(item) === navDrop.value?.key)
    if (target) moveNavItem(navPress.item, target, navDrop.value.after)
  }
  if (navTouching.value) {
    navSuppressClick = true
    window.setTimeout(() => { navSuppressClick = false }, 300)
  }
  endNavTouch()
}

function onNavClick(item: NavItem) {
  if (navSuppressClick) return
  if (activeView.value === 'mail') openTerminal({ view: conversationView.value })
  if (item.desktopKey) selectNativeDesktop(item.desktopKey)
  else selectFilter(item.id, item.connectorId)
}

function onNavWheel(event: WheelEvent) {
  (event.currentTarget as HTMLElement).scrollLeft += event.deltaY
}

function onNavContextMenu(event: Event) {
  if (navPress || navTouching.value) event.preventDefault()
}

function onNavKeydown(event: KeyboardEvent, item: NavItem) {
  if (!event.altKey || (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') || !item.members.length) return
  event.preventDefault()
  const items = navItems.value
  const target = items[items.indexOf(item) + (event.key === 'ArrowRight' ? 1 : -1)]
  if (!target?.members.length) return
  moveNavItem(item, target, event.key === 'ArrowRight')
}

function storeDesktopKey(key: string) {
  nativeDesktopKey.value = key
  writeStored(NATIVE_DESKTOP_KEY, key)
}

function showInfoStream() {
  showFiltered.value = false
  if (viewMode.value === 'native') {
    viewMode.value = 'info'
    writeStored(VIEW_MODE_KEY, 'info')
  }
}

function showInfoView() {
  const desktop = activeNativeDesktop.value
  showInfoStream()
  showInstances.value = false
  const selected = selectedConversationConnector.value
  if (!desktop || (selected?.native && (selected.nativeDesktop || selected.id) === desktop.key)) return
  const { connector } = desktop
  selectFilter(connector.kind === 'qq' ? 'protocol:qq' : `channel:${channelLabel(connector)}`, connector.id)
}

function showNativeView(connector?: Connector | null) {
  if (activeView.value !== 'chat') openTerminal({ view: 'chat' })
  const target = connector ?? activeNativeDesktop.value?.connector ?? selectedConversationConnector.value
  if (target?.native) {
    storeDesktopKey(target.nativeDesktop || target.id)
  } else {
    const keys = new Set(filterConnectors(activeFilter.value, activeConnectorId.value)
      .map((item) => item.nativeDesktop || item.id))
    const desktops = nativeDesktops.value
    const scoped = desktops.filter((desktop) => keys.has(desktop.key))
    const choices = scoped.length ? scoped : desktops
    const desktop = choices.find((item) => item.key === nativeDesktopKey.value) ?? choices[0]
    if (!desktop) return
    storeDesktopKey(desktop.key)
  }
  viewMode.value = 'native'
  writeStored(VIEW_MODE_KEY, 'native')
  showInstances.value = false
  showFiltered.value = false
}

function isNavItemActive(item: { id: string, desktopKey: string, connectorId: string }) {
  if (item.desktopKey) return item.desktopKey === activeNativeDesktop.value?.key
  return activeFilter.value === item.id && (!item.connectorId || activeConnectorId.value === item.connectorId)
    && !overlayPane.value && !nativeViewActive.value
}

function selectNativeDesktop(key: string) {
  storeDesktopKey(key)
  showInstances.value = false
  showFiltered.value = false
  mobileThread.value = false
}

function uploadFiles(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  stageFiles(Array.from(input.files || []))
  input.value = ''
}

function startUpload(slot: DraftFile, conversation: Conversation) {
  const file = slot.source
  if (!file || slot.pending) return
  slot.error = ''
  const form = new FormData()
  form.append('file', file)
  slot.pending = api<{ attachment: StagedAttachment }>('/api/files', { method: 'POST', body: form })
    .then(async ({ attachment }) => {
      if (!supportsAttachment(conversation.capabilities ?? [], attachment.mimeType, attachment.fileName)) {
        await api('/api/files/' + encodeURIComponent(attachment.id), { method: 'DELETE' })
        throw new Error('无法验证媒体格式')
      }
      slot.ready = attachment
      slot.source = undefined
    })
    .catch((error) => {
      slot.error = error instanceof Error ? error.message : String(error)
    })
    .finally(() => {
      slot.pending = undefined
      void processLocalSends(conversation.id)
    })
}

function stageFiles(selectedFiles: File[]) {
  const conversation = selectedConversation.value
  if (!conversation || !canSendFiles.value || !selectedFiles.length) return
  if (staged.value.length + selectedFiles.length > 10) {
    notify('每条消息最多添加 10 个附件。')
    return
  }
  const capabilities = conversation.capabilities ?? []
  for (const file of selectedFiles) {
    if (!file.size || file.size > (deviceConversation.value ? 10 : 25) * 1024 * 1024) {
      notify('文件为空或超出大小限制：' + file.name)
      return
    }
    if (deviceConversation.value && (file.name.length > 120 || /[\\/:*?"<>|\u0000-\u001f]/.test(file.name))) {
      notify('文件名不符合设备接入限制：' + file.name)
      return
    }
    if (!supportsAttachment(capabilities, file.type, file.name)) {
      notify('此接入不支持发送 ' + file.name)
      return
    }
  }
  for (const file of selectedFiles) {
    const slot = reactive<DraftFile>({
      id: crypto.randomUUID(), fileName: file.name, mimeType: file.type, sizeBytes: file.size, source: file,
    })
    staged.value.push(slot)
    startUpload(slot, conversation)
  }
}

function releasePreview(slot: DraftFile) {
  if (!slot.previewUrl) return
  URL.revokeObjectURL(slot.previewUrl)
  slot.previewUrl = undefined
}

async function discardUpload(slot: DraftFile) {
  releasePreview(slot)
  await slot.pending
  if (!slot.ready) return
  try {
    await api('/api/files/' + encodeURIComponent(slot.ready.id), { method: 'DELETE' })
  } catch (error) {
    notify('附件清理失败：' + (error instanceof Error ? error.message : String(error)))
  }
}

type Sticker = { id: string, fileName: string, mimeType: string, sizeBytes: number, sha256: string, path: string }
type StickerPack = { id: string, name: string, images: Sticker[] }
const FAVORITES = 'favorites'
const stickerOpen = ref(false)
const stickerFavorites = ref<Sticker[]>([])
const stickerPacks = ref<StickerPack[]>([])
const stickerTab = ref(FAVORITES)
const stickersLoaded = ref(false)
const stickersLoading = ref(false)
const stickersFailed = ref(false)
const stickerPicker = ref<HTMLElement | null>(null)
const canSendImages = computed(() => canSendFiles.value && supportsAttachment(
  selectedConversation.value?.capabilities ?? [], 'image/gif', 'sticker.gif',
))
const visibleStickers = computed(() => stickerTab.value === FAVORITES
  ? stickerFavorites.value
  : stickerPacks.value.find((pack) => pack.id === stickerTab.value)?.images ?? [])

function withPath(sticker: Omit<Sticker, 'path'>): Sticker {
  return { ...sticker, path: `${appPath('/api/sticker-images')}/${encodeURIComponent(sticker.id)}` }
}

async function loadStickerPacks() {
  const data = await api<{ packs: StickerPack[], favorites: Omit<Sticker, 'path'>[] }>('/api/sticker-packs')
  stickerPacks.value = data.packs.map((pack) => ({ ...pack, images: pack.images.map(withPath) }))
  stickerFavorites.value = data.favorites.map(withPath)
  stickersLoaded.value = true
  if (stickerTab.value !== FAVORITES && !stickerPacks.value.some((pack) => pack.id === stickerTab.value)) {
    stickerTab.value = FAVORITES
  }
}

async function loadStickers() {
  stickersLoading.value = true
  stickersFailed.value = false
  try {
    await loadStickerPacks()
  } catch {
    stickersFailed.value = true
  } finally {
    stickersLoading.value = false
  }
}

function toggleStickers() {
  stickerOpen.value = !stickerOpen.value
  if (stickerOpen.value && !stickersLoading.value) void loadStickers()
}

function pickSticker(sticker: Sticker) {
  stickerOpen.value = false
  const conversation = selectedConversation.value
  if (!conversation || !canSendImages.value) return
  void enqueueSend({ conversation, sticker, body: '', mentions: [], files: [] })
}

async function stageSticker(sticker: Sticker) {
  const response = await fetch(sticker.path, { credentials: 'same-origin' })
  if (!response.ok) throw new Error('sticker_unavailable')
  const form = new FormData()
  form.append('file', new File([await response.blob()], sticker.fileName, { type: sticker.mimeType }))
  const { attachment } = await api<{ attachment: StagedAttachment }>('/api/files', { method: 'POST', body: form })
  return attachment
}

const packManageOpen = ref(false)
const packBusy = ref(false)
const managedPackId = ref(FAVORITES)
const selectedImageId = ref('')
const newPackName = ref('')
const renamedPackName = ref('')
const managedPack = computed(() => stickerPacks.value.find((pack) => pack.id === managedPackId.value) ?? null)
const managedImages = computed(() => managedPackId.value === FAVORITES
  ? stickerFavorites.value : managedPack.value?.images ?? [])
const selectedImage = computed(() => managedImages.value.find((image) => image.id === selectedImageId.value) ?? null)
const moveTargets = computed(() => stickerPacks.value.filter((pack) => pack.id !== managedPackId.value))

function openPackManager() {
  stickerOpen.value = false
  packManageOpen.value = true
  selectManagedPack(stickerTab.value)
}

function selectManagedPack(id: string) {
  managedPackId.value = id
  selectedImageId.value = ''
  renamedPackName.value = managedPack.value?.name ?? ''
}

async function runPackAction(action: () => Promise<void>, failure: string) {
  packBusy.value = true
  try {
    await action()
    await loadStickerPacks()
  } catch (error) {
    notify(`${failure}：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    packBusy.value = false
  }
}

const packJson = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
})

async function createStickerPack() {
  const name = newPackName.value.trim()
  if (!name) return
  await runPackAction(async () => {
    const { pack } = await api<{ pack: StickerPack }>('/api/sticker-packs', packJson('POST', { name }))
    newPackName.value = ''
    managedPackId.value = pack.id
    selectedImageId.value = ''
    renamedPackName.value = pack.name
  }, '新建失败')
}

async function renameStickerPack() {
  const pack = managedPack.value
  const name = renamedPackName.value.trim()
  if (!pack || !name || name === pack.name) return
  await runPackAction(async () => {
    await api(`/api/sticker-packs/${pack.id}`, packJson('PUT', { name }))
  }, '重命名失败')
}

async function deleteStickerPack() {
  const pack = managedPack.value
  if (!pack || !window.confirm(`删除系列“${pack.name}”及其中 ${pack.images.length} 张图片？删除后无法恢复。`)) return
  await runPackAction(async () => {
    await api(`/api/sticker-packs/${pack.id}`, { method: 'DELETE' })
    selectManagedPack(FAVORITES)
  }, '删除失败')
}

async function moveStickerPack(id: string, offset: number) {
  const ids = stickerPacks.value.map((pack) => pack.id)
  const from = ids.indexOf(id)
  const to = from + offset
  if (from < 0 || to < 0 || to >= ids.length) return
  ids.splice(to, 0, ...ids.splice(from, 1))
  await runPackAction(async () => {
    await api('/api/sticker-packs/order', packJson('PUT', { ids }))
  }, '排序失败')
}

async function addPackImages(event: Event) {
  const input = event.target as HTMLInputElement
  const files = [...(input.files ?? [])]
  input.value = ''
  if (!files.length) return
  const url = managedPackId.value === FAVORITES ? '/api/sticker-favorites' : `/api/sticker-packs/${managedPackId.value}/images`
  await runPackAction(async () => {
    for (const file of files) {
      const form = new FormData()
      form.append('file', file)
      await api(url, { method: 'POST', body: form })
    }
  }, '添加失败')
}

async function shiftPackImage(offset: number) {
  const pack = managedPack.value
  const image = selectedImage.value
  if (!pack || !image) return
  const ids = pack.images.map((item) => item.id)
  const from = ids.indexOf(image.id)
  const to = from + offset
  if (to < 0 || to >= ids.length) return
  ids.splice(to, 0, ...ids.splice(from, 1))
  await runPackAction(async () => {
    await api(`/api/sticker-packs/${pack.id}/images/order`, packJson('PUT', { ids }))
  }, '排序失败')
}

async function favoritePackImage() {
  const image = selectedImage.value
  if (!image) return
  await runPackAction(async () => {
    await api('/api/sticker-favorites', packJson('POST', { imageId: image.id }))
    notify('已收藏')
  }, '收藏失败')
}

async function movePackImage(event: Event) {
  const select = event.target as HTMLSelectElement
  const target = select.value
  select.value = ''
  const pack = managedPack.value
  const image = selectedImage.value
  if (!pack || !image || !target) return
  await runPackAction(async () => {
    await api(`/api/sticker-packs/${pack.id}/images/${image.id}`, packJson('PUT', { packId: target }))
    selectedImageId.value = ''
  }, '移动失败')
}

async function removePackImage() {
  const image = selectedImage.value
  if (!image) return
  await runPackAction(async () => {
    await api(managedPack.value
      ? `/api/sticker-packs/${managedPack.value.id}/images/${image.id}`
      : `/api/sticker-favorites/${image.id}`, { method: 'DELETE' })
    selectedImageId.value = ''
  }, '移除失败')
}

const favoritedAttachmentIds = ref(new Set<string>())

function canFavorite(file: Attachment) {
  return /^image\/(png|jpeg|gif|webp)$/.test(file.mimeType ?? '') && Number(file.sizeBytes ?? 0) <= 3 * 1024 * 1024
}

async function favoriteAttachment(file: Attachment) {
  try {
    await api('/api/sticker-favorites', packJson('POST', { attachmentId: file.id }))
    favoritedAttachmentIds.value = new Set([...favoritedAttachmentIds.value, file.id])
  } catch (error) {
    notify(`收藏失败：${error instanceof Error ? error.message : String(error)}`)
  }
}

function onStickerPointer(event: PointerEvent) {
  if (stickerOpen.value && !stickerPicker.value?.contains(event.target as Node)) stickerOpen.value = false
}

function onStickerKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !stickerOpen.value) return
  stickerOpen.value = false
  stickerPicker.value?.querySelector<HTMLElement>('.sticker-toggle')?.focus()
}

function onPackDialogKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && packManageOpen.value) packManageOpen.value = false
}

watch(selectedId, () => { stickerOpen.value = false })
watch(canSendImages, (value) => { if (!value) { stickerOpen.value = false; packManageOpen.value = false } })

function removeStaged(index: number) {
  const [removed] = staged.value.splice(index, 1)
  if (removed) void discardUpload(removed)
}

type LocalSend = {
  id: string
  conversation: Conversation
  body: string
  mentions: string[]
  files: StagedAttachment[]
  uploads?: DraftFile[]
  sticker?: Sticker
  occurredAt: string
  failed: boolean
  paused?: boolean
  request?: { fingerprint: string, clientRequestId: string }
}
const localSends = ref<LocalSend[]>([])
const processingSends = new Set<string>()
const composerQueue = computed(() => localSends.value.filter((item) => item.conversation.id === selectedId.value))

function localAttachments(item: LocalSend): Attachment[] {
  if (item.sticker && !item.files.length) {
    return [{ ...item.sticker, presentation: 'sticker', previewUrl: item.sticker.path }]
  }
  if (!item.uploads) return item.files.map((file) => ({ ...file, downloadable: true }))
  return item.uploads.map((slot) => {
    if (slot.ready) return { ...slot.ready, downloadable: true }
    if (slot.source && /^image\/(?:png|jpeg|gif|webp)$/.test(slot.source.type)) {
      slot.previewUrl ??= URL.createObjectURL(slot.source)
    }
    return { id: slot.id, fileName: slot.fileName, mimeType: slot.mimeType, sizeBytes: slot.sizeBytes, previewUrl: slot.previewUrl }
  })
}

function updateLocalSendMessage(item: LocalSend) {
  const pending = new Map(acceptedMessages.value)
  const files = localAttachments(item)
  pending.set(item.id, {
    id: item.id, conversationId: item.conversation.id, connectorId: item.conversation.connectorId,
    channelLabel: channelLabel(item.conversation), accountLabel: connectorAccount(item.conversation.connectorId),
    direction: 'outbound', senderName: '我', authorRole: 'owner', body: item.sticker ? '[表情]' : item.body,
    occurredAt: item.occurredAt, contentType: files.length ? 'mixed' : 'text',
    deliveryState: item.failed ? (item.paused ? 'local_paused' : 'local_failed')
      : item.uploads ? 'local_uploading' : 'local_waiting',
    attachments: files,
  })
  acceptedMessages.value = pending
}

async function processLocalSends(conversationId: string) {
  if (processingSends.has(conversationId)) return
  processingSends.add(conversationId)
  try {
    while (true) {
      const item = localSends.value.find((entry) => entry.conversation.id === conversationId)
      if (!item || item.failed) break
      try {
        if (item.uploads) {
          if (item.uploads.some((slot) => slot.pending)) break
          item.files = item.uploads.map((slot) => {
            if (!slot.ready) throw new Error(slot.fileName + ' 上传失败，' + (slot.error || '请重试'))
            return slot.ready
          })
          item.uploads.forEach(releasePreview)
          item.uploads = undefined
          updateLocalSendMessage(item)
        }
        if (item.sticker && !item.files.length) {
          item.files = [await stageSticker(item.sticker)]
          updateLocalSendMessage(item)
        }
        const pendingRequest = item.request ?? await getPendingSendRequestKey(
          conversationId, JSON.stringify([item.body, item.mentions]), item.files.map((file) => file.id),
        )
        item.request = pendingRequest
        const accepted = await api<{ ok: boolean, messageId?: string, commandId?: string, state?: string }>('/api/messages/send', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({
            conversationId, body: item.body, attachmentIds: item.files.map((file) => file.id),
            ...(item.mentions.length ? { mentions: item.mentions } : {}),
            clientRequestId: pendingRequest.clientRequestId,
          }),
        })
        const state = accepted.state
        if (!isAcceptedSendResponse(accepted)) throw new Error('send_acceptance_unconfirmed')
        try {
          clearPendingSendRequestKey(pendingRequest.fingerprint, pendingRequest.clientRequestId)
        } catch {
          notify('消息已提交，浏览器未能清理发送记录。')
        }
        const pending = new Map(acceptedMessages.value)
        const localMessage = pending.get(item.id)
        pending.delete(item.id)
        if (localMessage && !snapshot.value.messages.some((message) => message.id === accepted.messageId)) {
          pending.set(accepted.messageId!, {
            ...localMessage, id: accepted.messageId!,
            deliveryState: state === 'completed' ? 'delivered' : state === 'manual_review' ? 'uncertain'
              : state === 'pending' || state === 'leased' ? 'queued' : state || 'queued',
          })
        }
        acceptedMessages.value = pending
        localSends.value = localSends.value.filter((entry) => entry.id !== item.id)
        refreshLoop?.wake()
      } catch (error) {
        item.failed = true
        updateLocalSendMessage(item)
        notify(`发送失败：${error instanceof Error ? error.message : String(error)}`)
        break
      }
    }
  } finally {
    processingSends.delete(conversationId)
  }
}

function retryLocalSend(message: Pick<Message, 'id'>) {
  const item = localSends.value.find((entry) => entry.id === message.id)
  if (!item || !item.failed) return
  item.failed = false
  item.paused = false
  item.uploads?.forEach((file) => startUpload(file, item.conversation))
  updateLocalSendMessage(item)
  void processLocalSends(item.conversation.id)
}

function cancelUploading(message: Pick<Message, 'id'>) {
  const item = localSends.value.find((entry) => entry.id === message.id)
  if (!item?.uploads || item.failed) return
  const restore = selectedId.value === item.conversation.id && !draft.value && !staged.value.length
  if (restore) {
    item.uploads.forEach(releasePreview)
    draft.value = item.body
    staged.value = item.uploads
    rememberedMentions.value = item.mentions
    composerInput.value?.focus()
  } else {
    if (!window.confirm('取消这条消息并移除其中的附件？正在编辑的草稿将保留。')) return
    item.uploads.forEach((file) => void discardUpload(file))
  }
  forgetLocalSend(item)
  void processLocalSends(item.conversation.id)
}

function forgetLocalSend(item: LocalSend) {
  localSends.value = localSends.value.filter((entry) => entry.id !== item.id)
  const pending = new Map(acceptedMessages.value)
  pending.delete(item.id)
  acceptedMessages.value = pending
}

function removeLocalSend(message: Pick<Message, 'id'>) {
  const item = localSends.value.find((entry) => entry.id === message.id)
  if (!item || !item.failed) return
  const warning = item.request ? '提交结果尚未确认，消息可能已经发送。' : ''
  if (!window.confirm(warning + '移除这条消息后，后续消息将暂停，确定移除吗？')) return
  try {
    if (item.request) clearPendingSendRequestKey(item.request.fingerprint, item.request.clientRequestId)
  } catch (error) {
    notify(`无法移除：${error instanceof Error ? error.message : String(error)}`)
    return
  }
  if (!item.request) item.uploads?.forEach((file) => void discardUpload(file))
  forgetLocalSend(item)
  const next = localSends.value.find((entry) => entry.conversation.id === item.conversation.id)
  if (next) {
    next.failed = true
    next.paused = true
    updateLocalSendMessage(next)
  }
}

function onPreloadError(event: Event) {
  event.preventDefault()
  refreshReason.value = '组件加载失败，重新加载'
}

function reloadTerminal() {
  storeComposer()
  if (localSends.value.length || draftCache.size) {
    notify('有草稿或待发消息，请处理后再刷新')
    return
  }
  if (mailMounted.value && !window.confirm('请先保存邮件草稿。现在刷新消息中心？')) return
  const url = new URL(location.href)
  url.search = new URLSearchParams({ view: activeView.value }).toString()
  if (showMail.value) {
    if (mailRoute.value.conversationId) url.searchParams.set('conversation', mailRoute.value.conversationId)
    if (mailRoute.value.messageId) url.searchParams.set('mailMessage', mailRoute.value.messageId)
  } else {
    if (!nativeViewActive.value && selectedId.value) url.searchParams.set('conversation', selectedId.value)
    if (focusedMessageId.value) url.searchParams.set('messageId', focusedMessageId.value)
    if (smsSourceId.value) url.searchParams.set('connectorId', smsSourceId.value)
  }
  location.replace(url)
}

function warnPendingSends(event: BeforeUnloadEvent) {
  if (!localSends.value.length) return
  event.preventDefault()
  event.returnValue = ''
}

async function enqueueSend(input: Pick<LocalSend, 'conversation' | 'body' | 'mentions' | 'files' | 'uploads' | 'sticker'>) {
  const item: LocalSend = {
    ...input, id: 'local-' + crypto.randomUUID(), occurredAt: new Date().toISOString(), failed: false,
  }
  const { conversation } = item
  localSends.value = [...localSends.value, item]
  updateLocalSendMessage(item)
  void processLocalSends(conversation.id)
  if (!historicalThread.value && (!threadVirtualizer.value.isAtEnd() || aroundRequest)) {
    await nextTick()
    if (!overlayPane.value && !historicalThread.value && selectedId.value === conversation.id) {
      takeOverReading()
      threadVirtualizer.value.scrollToEnd()
    }
  }
}

function send() {
  const conversation = selectedConversation.value
  if (!conversation || !canSend.value) return
  void enqueueSend({
    conversation, body: draft.value, files: [], uploads: staged.value.length ? [...staged.value] : undefined,
    mentions: mentionable.value ? rememberedMentions.value.filter((name) => draft.value.includes('@' + name)) : [],
  })
  draft.value = ''
  staged.value = []
  rememberedMentions.value = []
  draftCache.delete(conversation.id)
}

const MENTION_TRIGGER = /(^|\s)@([^\s@]{0,64})$/
const composerInput = ref<HTMLTextAreaElement | null>(null)
const rememberedMentions = ref<string[]>([])
const mentionPicker = ref<{ start: number, query: string } | null>(null)
const mentionIndex = ref(0)
const avatarMenu = ref<{ x: number, y: number, message: Message } | null>(null)
let avatarPressTimer: number | undefined

const mentionable = computed(() => {
  const conversation = selectedConversation.value
  return Boolean(canSendText.value && conversation?.conversationType === 'group'
    && (conversation.connectorKind === 'qq' || conversation.connectorKind === 'wechat'))
})
const mentionCandidates = computed(() => {
  const picker = mentionPicker.value
  if (!picker || !mentionable.value) return []
  const query = picker.query.toLowerCase()
  return snapshot.value.members.filter((name) => name.toLowerCase().includes(query)).slice(0, 8)
})

function updateMentionPicker() {
  const input = composerInput.value
  if (!input || !mentionable.value) { mentionPicker.value = null; return }
  const caret = input.selectionStart ?? 0
  const match = MENTION_TRIGGER.exec(draft.value.slice(0, caret))
  if (!match) { mentionPicker.value = null; return }
  mentionPicker.value = { start: caret - match[2].length - 1, query: match[2] }
  mentionIndex.value = 0
}

function rememberMention(name: string) {
  if (!rememberedMentions.value.includes(name)) rememberedMentions.value = [...rememberedMentions.value, name]
}

function chooseMention(name: string) {
  const input = composerInput.value
  const picker = mentionPicker.value
  if (!input || !picker) return
  const caret = input.selectionStart ?? picker.start
  const insert = `@${name} `
  draft.value = draft.value.slice(0, picker.start) + insert + draft.value.slice(caret)
  rememberMention(name)
  mentionPicker.value = null
  void nextTick(() => {
    input.focus()
    const position = picker.start + insert.length
    input.setSelectionRange(position, position)
  })
}

function insertMention(name: string) {
  const separator = draft.value && !/\s$/.test(draft.value) ? ' ' : ''
  draft.value = `${draft.value}${separator}@${name} `
  rememberMention(name)
  void nextTick(() => {
    const input = composerInput.value
    input?.focus()
    input?.setSelectionRange(draft.value.length, draft.value.length)
  })
}

function canActOnSender(message: Message) {
  return mentionable.value && message.direction === 'inbound' && !message.presentation
    && message.senderName.trim().length > 0
}

function inFlightOperation(message: Message) {
  const connector = snapshot.value.connectors.find((item) => item.id === message.connectorId)
  return connector?.activity?.messageId === message.id ? connector : null
}

function canRecall(message: Message) {
  return message.direction === 'outbound'
    && Boolean(message.recallable || (message.recallUntil && Date.parse(message.recallUntil) > Date.now()))
}

const RECALL_ERRORS: Record<string, string> = {
  message_in_flight: '消息已交给设备正在发送，请稍后再试',
  recall_window_closed: '已超过可撤回时间（2 分钟）',
  recall_not_supported: '该渠道不支持撤回',
  message_not_recallable: '这条消息当前无法撤回',
  recall_target_not_found: '在聊天里没有找到这条消息',
  recall_target_ambiguous: '聊天里有多条相同消息，无法确定撤回哪一条',
}

async function recallMessage() {
  const message = avatarMenu.value?.message
  avatarMenu.value = null
  if (!message) return
  const running = inFlightOperation(message)
  if (running) return abortOperation(running)
  const action = message.recallable ? '取消发送' : '撤回'
  try {
    await api(`/api/messages/${encodeURIComponent(message.id)}/recall`, { method: 'POST' })
  } catch (error) {
    const code = error instanceof Error ? error.message : String(error)
    notify(`${action}失败：${RECALL_ERRORS[code] || code}`)
    return
  }
  try {
    await load(selectedId.value, true)
  } catch {
    notify(`已提交${action}，列表稍后自动刷新`)
  }
}

function onBubbleContextmenu(event: MouseEvent, message: Message) {
  if (!canRecall(message)) return
  event.preventDefault()
  openAvatarMenu(event, message)
}

function openAvatarMenu(event: { clientX: number, clientY: number }, message: Message) {
  avatarMenu.value = {
    x: Math.min(event.clientX, window.innerWidth - 140),
    y: Math.min(event.clientY, window.innerHeight - 130),
    message,
  }
}

function onAvatarContextmenu(event: MouseEvent, message: Message) {
  if (!canActOnSender(message) && !canRecall(message)) return
  event.preventDefault()
  openAvatarMenu(event, message)
}

function onAvatarTouchStart(event: TouchEvent, message: Message) {
  if (!canActOnSender(message)) return
  const touch = event.touches[0]
  if (!touch) return
  const point = { clientX: touch.clientX, clientY: touch.clientY }
  cancelAvatarPress()
  avatarPressTimer = window.setTimeout(() => openAvatarMenu(point, message), 500)
}

function cancelAvatarPress() {
  if (avatarPressTimer) window.clearTimeout(avatarPressTimer)
  avatarPressTimer = undefined
}

function mentionSender() {
  const message = avatarMenu.value?.message
  avatarMenu.value = null
  if (message) insertMention(message.senderName)
}

async function directChatSender() {
  const message = avatarMenu.value?.message
  avatarMenu.value = null
  if (!message) return
  try {
    const result = await api<{ conversationId: string }>(`/api/messages/${encodeURIComponent(message.id)}/direct`)
    if (listItems.value.some((entry) => entry.id === result.conversationId)) selectConversationById(result.conversationId)
    else notify('私聊会话还没同步到列表，稍后再试')
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    notify(reason.includes('direct_conversation_not_found') ? `还没有与「${message.senderName}」的私聊会话` : `打开私聊失败：${reason}`)
  }
}

async function patSender() {
  const message = avatarMenu.value?.message
  avatarMenu.value = null
  if (!message) return
  try {
    await api(`/api/messages/${encodeURIComponent(message.id)}/pat`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ clientRequestId: `web-${crypto.randomUUID()}` }),
    })
  } catch (error) {
    notify(`拍一拍失败：${error instanceof Error ? error.message : String(error)}`)
    return
  }
  try {
    await load(selectedId.value, true)
  } catch {
    notify('已发出，列表稍后自动刷新')
  }
}

function onMenuPointer(event: PointerEvent) {
  if (avatarMenu.value && !(event.target as Element | null)?.closest('.avatar-menu')) avatarMenu.value = null
}

function onMenuKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && avatarMenu.value) avatarMenu.value = null
}

const fileDragDepth = ref(0)
const fileDragActive = computed(() => fileDragDepth.value > 0)

function carriesFiles(event: DragEvent) {
  return Boolean(event.dataTransfer?.types.includes('Files'))
}

function onFileDragEnter(event: DragEvent) {
  if (!carriesFiles(event)) return
  event.preventDefault()
  fileDragDepth.value += 1
}

function onFileDragOver(event: DragEvent) {
  if (!carriesFiles(event)) return
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = canSendFiles.value ? 'copy' : 'none'
}

function onFileDragLeave(event: DragEvent) {
  if (!carriesFiles(event)) return
  fileDragDepth.value = Math.max(0, fileDragDepth.value - 1)
}

function onFileDrop(event: DragEvent) {
  if (!carriesFiles(event)) return
  event.preventDefault()
  fileDragDepth.value = 0
  if (!canSendFiles.value) {
    notify('此会话不支持发送附件')
    return
  }
  const transfer = event.dataTransfer
  if (!transfer) return
  const files: File[] = []
  let skippedDirectories = 0
  for (const item of Array.from(transfer.items)) {
    if (item.kind !== 'file') continue
    if (item.webkitGetAsEntry()?.isDirectory) {
      skippedDirectories += 1
      continue
    }
    const file = item.getAsFile()
    if (file) files.push(file)
  }
  if (skippedDirectories) notify(`已跳过 ${skippedDirectories} 个文件夹`)
  if (files.length) stageFiles(files)
}

function onAttachmentDragStart(event: DragEvent, file: Attachment) {
  if (!file.downloadable || !event.dataTransfer) return
  const url = new URL(filePath(file), window.location.href).href
  const mime = isImage(file) ? file.mimeType || 'application/octet-stream' : 'application/octet-stream'
  event.dataTransfer.setData('DownloadURL', `${mime}:${file.fileName.replace(/:/g, '_')}:${url}`)
  event.dataTransfer.setData('text/uri-list', url)
}

function onComposerPaste(event: ClipboardEvent) {
  const files = Array.from(event.clipboardData?.files ?? [])
  if (!files.length || !canSendFiles.value) return
  event.preventDefault()
  stageFiles(files)
}

function onComposerKeydown(event: KeyboardEvent) {
  if (mentionPicker.value && mentionCandidates.value.length && !event.isComposing) {
    const count = mentionCandidates.value.length
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      mentionIndex.value = (mentionIndex.value + (event.key === 'ArrowDown' ? 1 : count - 1)) % count
      return
    }
    if (event.key === 'Enter' || event.key === 'Tab') {
      event.preventDefault()
      chooseMention(mentionCandidates.value[mentionIndex.value])
      return
    }
  }
  if (event.key === 'Escape' && mentionPicker.value) {
    event.preventDefault()
    mentionPicker.value = null
    return
  }
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    send()
  }
}

const displayed = () => !window.frameElement || window.frameElement.getClientRects().length > 0

function refreshAllowed() {
  return !document.hidden && navigator.onLine
}

function onPageShow() {
  nowTick.value = Date.now()
  if (refreshAllowed()) refreshLoop?.start(true)
}

function onVisibilityChange() {
  nowTick.value = Date.now()
  if (refreshAllowed()) refreshLoop?.start(true)
  else {
    refreshLoop?.stop()
    cancelInboxRead()
  }
}

function onOffline() {
  refreshLoop?.stop()
  cancelInboxRead()
}

function onOnline() {
  if (refreshAllowed()) refreshLoop?.start(true)
}

const qqFaceTable = ref<QqFaceTable | null>(null)
function textParts(text: string) {
  return selectedConversationConnector.value?.kind === 'qq' ? splitQqFaces(text, qqFaceTable.value) : [{ type: 'text' as const, text }]
}

function clearMailResultParams(params: URLSearchParams) {
  params.delete('mail')
  params.delete('reason')
  const suffix = params.size ? '?' + params : ''
  window.history.replaceState(history.state, '', location.pathname + suffix + location.hash)
}

onMounted(() => {
  window.addEventListener('beforeunload', warnPendingSends)
  window.addEventListener('vite:preloadError', onPreloadError)
  window.addEventListener('message', onTerminalMessage)
  window.addEventListener('popstate', onTerminalPopState)
  navigator.serviceWorker?.addEventListener('message', onNotificationMessage)
  if (initialConversationId) parentMessage({ type: 'open-messages' })
  parentMessage({ type: 'terminal-ready' })
  parentMessage({ type: 'terminal-view', view: activeView.value })
  reportUnread()
  void mail.load().catch(() => {})
  const mailParams = new URLSearchParams(window.location.search)
  const mailResult = mailParams.get('mail')
  if (mailResult === 'connected') {
    showInstances.value = true
    notify('邮箱已连接')
    clearMailResultParams(mailParams)
  } else if (mailResult === 'error') {
    showInstances.value = true
    notify(`邮箱连接未完成：${mailErrorText(mailParams.get('reason') || 'mail_oauth_failed')}`)
    clearMailResultParams(mailParams)
  }
  fetch(appPath('/qq-faces/index.json')).then((response) => (response.ok ? response.json() : null)).then((table) => {
    if (table && typeof table === 'object') qqFaceTable.value = table
  }, () => {})
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register(appPath('/sw.js'), { scope: appPath('/') }).then(refreshPush, () => {})
  }
  let firstLoad = true
  // With the live socket open, changes arrive as wake-ups; the slow poll only refreshes connector presence.
  refreshLoop = createInboxRefreshLoop(async () => {
    if (!displayed() || inboxReads.isBusy()) return
    try {
      await load(selectedId.value, true)
      firstLoad = false
    } catch (error) {
      if (firstLoad && !(error instanceof DOMException && error.name === 'AbortError')) {
        notify(`加载失败：${error instanceof Error ? error.message : String(error)}`)
        firstLoad = false
      }
      throw error
    }
  }, refreshAllowed, window, () => (!displayed() ? 1_000 : liveSignal.connected() ? 60_000 : 5_000))
  refreshLoop.start(true)
  liveSignal.start()
  clockTimer = window.setInterval(() => { nowTick.value = Date.now() }, 60_000)
  window.addEventListener('pageshow', onPageShow)
  document.addEventListener('pointerdown', onStickerPointer)
  document.addEventListener('keydown', onStickerKeydown)
  document.addEventListener('keydown', onPackDialogKeydown)
  document.addEventListener('pointerdown', onMenuPointer)
  document.addEventListener('keydown', onMenuKeydown)
  window.addEventListener('pagehide', onOffline)
  window.addEventListener('online', onOnline)
  window.addEventListener('offline', onOffline)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onUnmounted(() => {
  clearThreadLocation()
  window.removeEventListener('beforeunload', warnPendingSends)
  window.removeEventListener('vite:preloadError', onPreloadError)
  window.removeEventListener('message', onTerminalMessage)
  window.removeEventListener('popstate', onTerminalPopState)
  navigator.serviceWorker?.removeEventListener('message', onNotificationMessage)
  localMediaObserver?.disconnect()
  for (const item of localSends.value) item.uploads?.forEach(releasePreview)
  document.removeEventListener('pointerdown', onStickerPointer)
  document.removeEventListener('keydown', onStickerKeydown)
  document.removeEventListener('keydown', onPackDialogKeydown)
  document.removeEventListener('pointerdown', onMenuPointer)
  document.removeEventListener('keydown', onMenuKeydown)
  cancelAvatarPress()
  refreshLoop?.stop()
  liveSignal.stop()
  cancelInboxRead()
  if (toastTimer) window.clearTimeout(toastTimer)
  if (clockTimer) window.clearInterval(clockTimer)
  window.removeEventListener('pageshow', onPageShow)
  window.removeEventListener('pagehide', onOffline)
  window.removeEventListener('online', onOnline)
  window.removeEventListener('offline', onOffline)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>


<template>
  <FluentTheme mode="system">
  <main class="mc-shell" :class="{ 'is-thread-open': mobileThread, 'is-instances-open': overlayPane }">
    <header class="top-bar" aria-label="导航">
      <nav v-if="!standaloneMail && !embedded" class="terminal-channels" aria-label="消息渠道">
        <button type="button" class="terminal-channel" :aria-current="activeView === 'chat' && !showInstances && !showFiltered ? 'page' : undefined" @click="openTerminal({ view: 'chat' })">
          <AppIcon name="chat" :size="16" />聊天
        </button>
        <button type="button" class="terminal-channel" :aria-current="activeView === 'mail' && !showInstances && !showFiltered ? 'page' : undefined" @click="openTerminal({ view: 'mail' })">
          <AppIcon name="mail" :size="16" />邮件<span v-if="mailUnread" class="nav-count is-unread">{{ mailUnread > 99 ? '99+' : mailUnread }}</span>
        </button>
        <button type="button" class="terminal-channel" :aria-current="activeView === 'sms' && !showInstances && !showFiltered ? 'page' : undefined" @click="openTerminal({ view: 'sms' })">
          <AppIcon name="chat" :size="16" />短信<span v-if="smsUnread" class="nav-count is-unread">{{ smsUnread > 99 ? '99+' : smsUnread }}</span>
        </button>
      </nav>

      <nav class="nav-scroll" :class="{ 'is-touch-dragging': navTouching }" aria-label="收件箱分类" @wheel="onNavWheel">
        <button
          v-for="filter in showMail ? [] : navItems"
          :key="`${filter.id}:${filter.connectorId}`"
          class="nav-item"
          :class="{
            active: isNavItemActive(filter),
            'is-dragging': navDrag === filter,
            'drop-before': navDrop?.key === navKey(filter) && !navDrop.after,
            'drop-after': navDrop?.key === navKey(filter) && navDrop.after,
          }"
          type="button"
          :draggable="filter.members.length > 0"
          :data-nav-key="filter.members.length ? navKey(filter) : undefined"
          :title="filter.label"
          :aria-current="isNavItemActive(filter) ? 'page' : undefined"
          :data-channel="filter.channel || undefined"
          :data-unread-count="filter.unread"
          @dragstart="onNavDragStart($event, filter)"
          @dragover="onNavDragOver($event, filter)"
          @drop="onNavDrop($event, filter)"
          @dragend="onNavDragEnd"
          @keydown="onNavKeydown($event, filter)"
          @pointerdown="onNavPointerDown($event, filter)"
          @pointermove="onNavPointerMove"
          @pointerup="onNavPointerUp"
          @pointercancel="endNavTouch"
          @contextmenu="onNavContextMenu"
          @click="onNavClick(filter)"
        >
          <span
            class="nav-glyph"
            :class="filter.channel ? `channel-tone tone-${channelTone(filter.channel)}` : 'is-all'"
            aria-hidden="true"
          >
            <AppIcon v-if="!filter.channel" name="inbox" :size="16" />
            <AppIcon v-else-if="channelIcon(filter.channel)" :name="channelIcon(filter.channel)!" :size="16" />
            <template v-else>{{ channelGlyph(filter.channel) }}</template>
            <span v-if="filter.state" class="presence-dot nav-presence" :class="filter.state" />
          </span>
          <span class="nav-copy" :class="{ 'sms-line-nav': filter.id === 'sms' }">{{ filter.label }}</span>
          <span v-if="filter.state" class="sr-only">，{{ statusLabel(filter.state) }}</span>
          <span v-if="filter.unread" class="nav-count is-unread" aria-hidden="true">{{ filter.unread > 99 ? '99+' : filter.unread }}</span>
          <span v-else-if="!filter.desktopKey" class="nav-count" aria-hidden="true">{{ filter.count }}</span>
          <span v-if="filter.desktopKey && filter.unread" class="sr-only">，{{ filter.unread }} 条未读</span>
          <span v-else-if="!filter.desktopKey" class="sr-only">，{{ filter.count }} 个会话，{{ filter.unread }} 条未读</span>
        </button>
        <button
          v-if="!showMail"
          class="nav-item"
          :class="{ active: showFiltered }"
          type="button"
          title="已过滤"
          :aria-current="showFiltered ? 'page' : undefined"
          @click="showFilteredView"
        >
          <span class="nav-glyph is-system" aria-hidden="true"><AppIcon name="filter" :size="16" /></span>
          <span class="nav-copy">已过滤</span>
          <span class="nav-count" aria-hidden="true">{{ snapshot.filteredCount }}</span>
          <span class="sr-only">，{{ snapshot.filteredCount }} 条</span>
        </button>
      </nav>
      <button v-if="refreshReason" type="button" class="quiet-button app-update" :title="refreshReason" :aria-label="refreshReason" @click="reloadTerminal">
        <AppIcon name="refresh" :size="16" /><span>更新</span>
      </button>
      <div v-if="nativeDesktops.length && activeView === 'chat'" class="view-switch" role="group" aria-label="视图">
        <button type="button" :class="{ active: !nativeViewActive }" :aria-pressed="!nativeViewActive" @click="showInfoView()">解析</button>
        <button type="button" :class="{ active: nativeViewActive }" :aria-pressed="nativeViewActive" @click="showNativeView()">远程视图</button>
      </div>
      <button
        class="nav-item icon-only"
        :class="{ active: showInstances }"
        type="button"
        aria-label="接入管理"
        title="接入管理"
        :aria-current="showInstances ? 'page' : undefined"
        @click="showConnectorManagement"
      >
        <span class="nav-glyph is-system" :data-alert="reachableConnectorCount < snapshot.connectors.length || undefined" aria-hidden="true">
          <AppIcon name="settings" :size="16" />
        </span>
      </button>
    </header>

    <iframe
      v-if="activeNativeDesktop && !overlayPane"
      :key="activeNativeDesktop.key"
      class="native-frame"
      :src="activeNativeDesktop.src"
      :title="activeNativeDesktop.label"
      allow="clipboard-read; clipboard-write; autoplay; fullscreen"
      :inert="!!nativeBusy"
    />
    <div v-if="activeNativeDesktop && !overlayPane && nativeBusy?.activity" class="native-guard" role="alertdialog" aria-live="assertive">
      <p>自动化操作中：{{ ACTIVITY_LABELS[nativeBusy.activity.kind] || '操作' }}…</p>
      <FluentButton
        type="button"
        :disabled="aborting === nativeBusy.activity.id"
        @click="abortOperation(nativeBusy)"
      >{{ aborting === nativeBusy.activity.id ? '正在终止…' : '终止' }}</FluentButton>
    </div>

    <section v-if="!overlayPane && !nativeViewActive" class="conversation-pane" aria-label="会话列表">
      <header class="pane-header">
        <div class="pane-title">
          <h1>{{ conversationListTitle }}</h1>
          <nav v-if="conversationListPath.length" class="conversation-breadcrumb" aria-label="会话列表路径">
            <template v-for="(crumb, index) in conversationListBreadcrumbs" :key="`${index}:${crumb}`">
              <button
                v-if="index < conversationListBreadcrumbs.length - 1"
                type="button"
                :aria-label="`返回${crumb}列表`"
                @click="navigateConversationListTo(index + 1)"
              >{{ crumb }}</button>
              <span v-else aria-current="page">{{ crumb }}</span>
              <AppIcon v-if="index < conversationListBreadcrumbs.length - 1" name="arrowRight" :size="12" aria-hidden="true" />
            </template>
          </nav>
          <p aria-live="polite">
            {{ displayedConversationCount }} 个会话<template v-if="displayedUnread"> · <strong>{{ displayedUnread }}</strong> 条未读</template>
          </p>
        </div>
        <FluentButton
          v-if="displayedUnread"
          class="quiet-button mark-all-read"
          type="button"
          :disabled="markingAllRead"
          title="将当前列表中的会话全部标为已读"
          @click="markAllRead"
        >全部已读</FluentButton>
        <FluentButton
          class="quiet-button refresh-button"
          :class="{ spinning: manualRefreshing }"
          type="button"
          aria-label="刷新"
          title="刷新"
          @click="refreshNow"
        ><AppIcon name="refresh" :size="18" /></FluentButton>
      </header>

      <div ref="conversationListElement" class="conversation-list">
        <div class="conversation-list-tools">
          <div class="conversation-search">
            <AppIcon class="search-icon" name="search" :size="16" />
            <FluentField
              v-model="conversationSearch"
              label="搜索会话"
              type="search"
              placeholder="搜索名称或消息"
            />
          </div>
          <button type="button" class="header-text-button message-search-trigger" @click="searchOpen = 'all'">
            <AppIcon name="search" :size="15" />搜索消息
          </button>
          <div class="segmented" role="group" aria-label="显示范围">
            <button
              type="button"
              :class="{ active: !unreadOnly }"
              :aria-pressed="!unreadOnly"
              title="显示全部会话"
              @click="unreadOnly = false"
            >全部</button>
            <button
              type="button"
              :class="{ active: unreadOnly }"
              :aria-pressed="unreadOnly"
              title="仅显示未读会话"
              @click="unreadOnly = true"
            >未读<span v-if="displayedUnread" class="segmented-dot" aria-hidden="true" /></button>
          </div>
        </div>

        <aside v-if="activeView === 'sms' && !loading" class="sms-connection" aria-label="短信接入">
          <div class="sms-connection-heading">
            <strong>收信线路</strong>
            <button v-if="smsSendConnectors.length" type="button" class="header-text-button" @click="newSmsConnector = smsSourceId; newSmsOpen = !newSmsOpen">新建短信</button>
            <button type="button" class="header-text-button" @click="showConnectorManagement">接入管理</button>
          </div>
          <form v-if="newSmsOpen" class="new-sms-form" @submit.prevent="openNewSms">
            <label>发送线路
              <select v-model="newSmsConnector" required>
                <option value="" disabled>选择线路</option>
                <option v-for="connector in smsSendConnectors" :key="connector.id" :value="connector.id">{{ sourceName(connector) }}</option>
              </select>
            </label>
            <label>电话号码
              <input v-model="newSmsNumber" type="tel" autocomplete="off" placeholder="输入电话号码" required>
            </label>
            <div class="new-sms-actions">
              <button type="button" class="panel-button" @click="newSmsOpen = false">取消</button>
              <button type="submit" class="panel-button primary" :disabled="newSmsBusy">打开会话</button>
            </div>
          </form>
          <p v-if="!smsConnectors.length">还没有接入短信线路。请在手机或 Mac 上启动短信同步。</p>
          <template v-else>
            <div class="sms-source-list" role="group" aria-label="按收信线路筛选">
              <div v-for="connector in smsConnectors" :key="connector.id" class="sms-source-row">
                <button type="button" class="sms-source" :aria-pressed="smsSourceId === connector.id"
                  @click="smsSourceId === connector.id ? selectFilter('all') : selectFilter('sms', connector.id)">
                  <span class="sms-source-name">
                    {{ connector.phoneNumber ? connector.displayName : sourceName(connector) }}
                    <strong v-if="connector.phoneNumber" dir="ltr">{{ connector.phoneNumber }}</strong>
                  </span>
                  <span class="presence" :class="connector.state"><span class="presence-dot" :class="connector.state" />{{ statusLabel(connector.state) }}</span>
                  <small v-if="connector.statusError && SMS_CONNECTION_ERRORS[connector.statusError]" class="sms-connection-error">{{ SMS_CONNECTION_ERRORS[connector.statusError] }}</small>
                </button>
                <button v-if="connector.phoneNumber" type="button" class="header-text-button sms-copy"
                  :aria-label="`复制 ${sourceName(connector)} 号码`" @click="copyNumber(connector.phoneNumber)">复制</button>
              </div>
            </div>
            <div v-if="smsSource" class="sms-source-summary">
              <span role="status">仅显示 {{ sourceName(smsSource) }}</span>
              <button type="button" class="header-text-button" @click="selectFilter('all')">清除筛选</button>
            </div>
            <p v-if="!smsReachable">可以查看已同步的消息。请检查手机或 Mac 的网络和短信同步状态。</p>
          </template>
        </aside>
        <details v-if="visibleSuggestions.length && !conversationListPath.length" class="contact-suggestions">
          <summary>可能是同一人 <span class="suggestion-count">{{ visibleSuggestions.length }}</span></summary>
          <ul>
            <li v-for="suggestion in visibleSuggestions" :key="suggestion.key" :data-suggestion-key="suggestion.key">
              <span class="suggestion-copy">
                <strong>{{ suggestion.name }}</strong>
                <small>{{ suggestion.items.map((item) => `${channelLabel(item)} · ${connectorAccount(item.connectorId)}`).join('、') }}<template v-if="suggestion.contactId">，加入已有联系人</template></small>
              </span>
              <button type="button" class="suggestion-action" :disabled="contactBusy" @click="confirmSuggestion(suggestion)">关联</button>
              <button type="button" class="suggestion-action quiet" @click="dismissSuggestion(suggestion)">忽略</button>
            </li>
          </ul>
        </details>

        <ul class="conversation-items">
          <li v-for="listFolder in listFolders" :key="listFolder.id">
            <button
              class="conversation-row conversation-folder-row"
              :class="{ active: listFolder.active, unread: listFolder.unreadCount > 0, muted: !listFolder.unreadCount }"
              type="button"
              :aria-label="`${listFolder.title}，${listFolder.count} ${getConversationFolder(listFolder.id)?.unit ?? ''}，${listFolder.unreadCount} 条未读`"
              :aria-current="listFolder.active ? 'true' : undefined"
              :data-list-folder="listFolder.id"
              :data-folder-count="listFolder.count"
              :data-unread-count="listFolder.unreadCount"
              @click="enterListFolder(listFolder.id)"
            >
              <span class="avatar conversation-avatar folder-avatar" aria-hidden="true">
                <AppIcon name="group" :size="18" />
              </span>
              <span class="conversation-copy">
                <span class="conversation-title-row">
                  <strong><span class="conversation-title">{{ listFolder.title }}</span></strong>
                  <AppIcon name="arrowRight" :size="14" aria-hidden="true" />
                </span>
                <span class="conversation-meta-row">
                  <span class="conversation-preview">{{ listFolder.count }} {{ getConversationFolder(listFolder.id)?.unit }}</span>
                  <span v-if="listFolder.unreadCount || listFolder.quietUnreadCount" class="unread-count" aria-hidden="true">
                    {{ (listFolder.unreadCount || listFolder.quietUnreadCount) > 99 ? '99+' : (listFolder.unreadCount || listFolder.quietUnreadCount) }}
                  </span>
                </span>
              </span>
            </button>
          </li>
          <li v-for="conversation in conversationRows" :key="conversation.id">
            <button
              class="conversation-row"
              :class="{
                active: isRowActive(conversation),
                pinned: conversation.pinned,
                folded: isFolded(conversation),
                unread: conversation.unreadCount > 0,
                muted: conversation.muted,
              }"
              type="button"
              :aria-current="isRowActive(conversation) ? 'true' : undefined"
              :data-conversation-id="conversation.id"
              :data-contact-id="conversation.contactId || undefined"
              :data-channel="conversation.channel"
              :data-conversation-type="conversation.conversationType || undefined"
              :data-unread-count="conversation.unreadCount"
              :data-pinned="conversation.pinned || undefined"
              @click="selectConversationById(conversation.id)"
            >
              <span class="avatar conversation-avatar" :class="`avatar-tone-${avatarTone(conversation.title)}`">
                <span aria-hidden="true">{{ initials(conversation.avatarLabel || conversation.title) }}</span>
                <img
                  v-if="conversation.avatarPath"
                  :key="avatarKey(conversation.avatarPath)"
                  :src="avatarSource(conversation.avatarPath)"
                  :data-avatar-path="conversation.avatarPath"
                  :data-avatar-revision="avatarRevision(conversation.avatarPath)"
                  alt=""
                  loading="lazy"
                  @load="imageLoaded"
                  @error="imageFailed"
                >
                <span
                  v-if="activeFilter === 'all' && !activeConnectorId && !conversation.contactId"
                  class="channel-badge channel-tone"
                  :class="`tone-${channelTone(conversation.channel)}`"
                  aria-hidden="true"
                ><AppIcon v-if="channelIcon(conversation.channel)" :name="channelIcon(conversation.channel)!" :size="12" /><template v-else>{{ channelGlyph(conversation.channel) }}</template></span>
              </span>
              <span class="conversation-copy">
                <span class="conversation-title-row">
                  <strong>
                    <AppIcon v-if="conversation.conversationType === 'group'" class="title-icon" name="group" :size="14" />
                    <AppIcon v-if="isFolded(conversation)" class="title-icon" name="archive" :size="14" />
                    <span class="conversation-title">{{ conversation.title }}</span>
                  </strong>
                  <span v-if="conversation.channels.length" class="contact-channels" aria-hidden="true">
                    <span
                      v-for="label in conversation.channels"
                      :key="label"
                      class="contact-channel channel-tone"
                      :class="`tone-${channelTone(label)}`"
                      :title="label"
                    ><AppIcon v-if="channelIcon(label)" :name="channelIcon(label)!" :size="11" /><template v-else>{{ channelGlyph(label) }}</template></span>
                  </span>
                  <AppIcon v-if="conversation.pinned" class="pin-icon" name="pin" :size="12" />
                  <span v-if="conversation.muted" class="muted-icon" role="img" aria-label="免打扰"><AppIcon name="bellOff" :size="13" /></span>
                  <time
                    :datetime="isoTime(conversation.lastMessageAt)"
                    :title="formatFullStamp(conversation.lastMessageAt)"
                  >{{ listTime(conversation.lastMessageAt) }}</time>
                </span>
                <span v-if="conversation.smsSource" class="sms-source-label">{{ conversation.smsSource }}</span>
                <span class="conversation-meta-row">
                  <span class="conversation-preview">{{ conversationPreview(conversation) }}</span>
                  <span v-if="conversation.unreadCount" class="unread-count" aria-hidden="true">{{ conversation.unreadCount > 99 ? '99+' : conversation.unreadCount }}</span>
                </span>
                <span class="sr-only">，<template v-if="conversation.channels.length">联系人，{{ conversation.channels.join('、') }}</template><template v-else>{{ conversation.channel }}</template><template v-if="conversationStateText(conversation)">，{{ conversationStateText(conversation) }}</template></span>
              </span>
            </button>
          </li>
        </ul>

        <div v-if="totalConversationPages > 1" class="conversation-pager">
          <FluentButton type="button" :disabled="conversationPage === 0" @click="showPreviousConversationPage">上一页</FluentButton>
          <span>{{ conversationRangeStart }}–{{ conversationRangeEnd }} / {{ displayedConversations.length }}</span>
          <FluentButton
            type="button"
            :disabled="conversationPage >= totalConversationPages - 1"
            @click="showNextConversationPage"
          >下一页</FluentButton>
        </div>
        <div v-if="!displayedConversations.length && !loading" class="empty-state">
          <span class="empty-glyph"><AppIcon :name="unreadOnly ? 'unread' : 'chat'" :size="22" /></span>
          <p>{{ conversationSearch.trim() ? '没有匹配的会话' : unreadOnly ? '没有未读会话' : smsSource ? '这条线路还没有短信' : '暂无会话' }}</p>
        </div>
        <div v-if="loading" class="loading-state"><span class="spinner" />正在载入</div>
      </div>
    </section>

    <section
      v-if="!overlayPane && !nativeViewActive"
      class="content-pane"
      aria-label="会话详情"
      @dragenter="onFileDragEnter"
      @dragover="onFileDragOver"
      @dragleave="onFileDragLeave"
      @drop="onFileDrop"
    >
      <div v-if="fileDragActive && selectedConversation" class="file-drop-overlay" :class="{ blocked: !canSendFiles }" aria-hidden="true">
        <AppIcon name="attach" :size="28" />
        <strong>{{ canSendFiles ? '松开以添加附件' : '此会话不支持发送附件' }}</strong>
      </div>
      <template v-if="selectedConversation && threadIdentity">
        <header class="thread-header" :class="{ 'sms-thread': conversationView === 'sms' }">
          <button class="quiet-button mobile-back" type="button" :aria-label="activeView === 'sms' ? '返回短信列表' : '返回收件箱'" @click="mobileThread = false">
            <AppIcon name="back" :size="18" />
          </button>
          <span class="avatar thread-avatar" :class="`avatar-tone-${avatarTone(threadIdentity.title)}`">
            <span aria-hidden="true">{{ initials(threadIdentity.label) }}</span>
            <img
              v-if="threadIdentity.avatarPath"
              :key="avatarKey(threadIdentity.avatarPath)"
              :src="avatarSource(threadIdentity.avatarPath)"
              :data-avatar-path="threadIdentity.avatarPath"
              :data-avatar-revision="avatarRevision(threadIdentity.avatarPath)"
              alt=""
              @load="imageLoaded"
              @error="imageFailed"
            >
          </span>
          <div class="thread-title">
            <h2>{{ threadIdentity.title }}<span v-if="threadIdentity.muted" class="muted-icon" role="img" aria-label="免打扰"><AppIcon name="bellOff" :size="14" /></span></h2>
            <p v-if="selectedContact" class="thread-subtitle">
              <span>联系人</span>
              <span v-if="smsSource">{{ sourceName(smsSource) }}</span>
              <span
                v-for="label in contactChannels"
                :key="label"
                class="channel-tag channel-tone"
                :class="`tone-${channelTone(label)}`"
              >{{ label }}</span>
            </p>
            <div v-if="crossChannelMembers.length" class="contact-channel-links" aria-label="联系人其他渠道">
              <button v-for="member in crossChannelMembers" :key="member.id" type="button" class="contact-channel-link"
                @click="openLinkedConversation(member.id, conversationViewFor(member.connectorKind))"
              >{{ channelLabel(member) }}<span v-if="connectorAccount(member.connectorId)"> · {{ connectorAccount(member.connectorId) }}</span></button>
            </div>
            <p v-if="!selectedContact" class="thread-subtitle">
              <span class="channel-tag channel-tone" :class="`tone-${channelTone(channelLabel(selectedConversation))}`">{{ channelLabel(selectedConversation) }}</span>
              <span v-if="connectorAccount(selectedConversation.connectorId)">{{ connectorAccount(selectedConversation.connectorId) }}</span>
              <span v-if="selectedConversation.conversationType === 'group'">群聊</span>
              <span v-else-if="selectedConversation.conversationType === 'direct'">私聊</span>
              <span class="presence" :class="selectedConversation.connectorState">
                <span class="presence-dot" :class="selectedConversation.connectorState" />接入{{ statusLabel(selectedConversation.connectorState) }}
              </span>
            </p>
            <button v-if="selectedConversation.peerNumber" type="button" class="sms-peer-number"
              :aria-label="`复制对方号码 ${selectedConversation.peerNumber}`" @click="copyNumber(selectedConversation.peerNumber)">
              对方 <bdi dir="ltr">{{ selectedConversation.peerNumber }}</bdi> · 复制
            </button>
          </div>
          <button
            v-if="canLinkContact || selectedContact"
            type="button"
            class="header-text-button"
            :aria-expanded="contactPanel !== ''"
            @click="openContactPanel"
          >{{ selectedContact ? '管理联系人' : '关联联系人' }}</button>
          <button type="button" class="quiet-button thread-tool" aria-label="搜索当前会话" title="搜索当前会话" @click="searchOpen = 'conversation'">
            <AppIcon name="search" :size="18" />
          </button>
          <button v-if="qqGroupFilesAvailable" type="button" class="quiet-button thread-tool" aria-label="群文件" title="群文件" @click="conversationFilesOpen = true">
            <AppIcon name="attach" :size="18" /><span>群文件</span>
          </button>
        </header>

        <section v-if="contactPanel" class="contact-panel" aria-label="联系人">
          <template v-if="contactPanel === 'link'">
            <label class="panel-field">
              <span>关联到</span>
              <select v-model="linkTarget">
                <option value="new">新建联系人</option>
                <option v-for="contact in snapshot.contacts" :key="contact.id" :value="contact.id">{{ contact.name }}</option>
              </select>
            </label>
            <label v-if="linkTarget === 'new'" class="panel-field">
              <span>名称</span>
              <input v-model="linkName" type="text" maxlength="100" @keydown.enter.prevent="submitLink">
            </label>
            <div class="panel-actions">
              <button type="button" class="panel-button" @click="contactPanel = ''">取消</button>
              <button type="button" class="panel-button primary" :disabled="contactBusy" @click="submitLink">关联</button>
            </div>
          </template>
          <template v-else-if="selectedContact">
            <label class="panel-field">
              <span>名称</span>
              <input v-model="contactNameDraft" type="text" maxlength="100" @keydown.enter.prevent="saveContactName">
              <button
                type="button"
                class="panel-button"
                :disabled="contactBusy || !contactNameDraft.trim() || contactNameDraft.trim() === selectedContact.name"
                @click="saveContactName"
              >保存</button>
            </label>
            <ul class="panel-links">
              <li v-for="member in contactMembers" :key="member.id">
                <span class="channel-tag channel-tone" :class="`tone-${channelTone(channelLabel(member))}`">{{ channelLabel(member) }}</span>
                <span class="panel-link-name">{{ connectorAccount(member.connectorId) }} · {{ member.title }}</span>
                <button
                  type="button"
                  class="panel-button"
                  :disabled="contactBusy || contactMembers.length < 2"
                  :title="contactMembers.length < 2 ? '至少保留一个会话，或删除联系人' : undefined"
                  @click="unlinkConversation(member.id)"
                >取消关联</button>
              </li>
            </ul>
            <div class="panel-actions">
              <button type="button" class="panel-button danger" :disabled="contactBusy" @click="deleteContact">{{ deleteArmed ? '确认删除（不删除消息）' : '删除联系人' }}</button>
              <button type="button" class="panel-button" @click="contactPanel = ''">关闭</button>
            </div>
          </template>
        </section>

        <div class="thread-viewport" :class="{ 'has-timeline': snapshot.messages.length }">
          <div ref="messageScrollEl" class="message-scroll" role="log" aria-label="消息记录" :aria-busy="detailLoading"
            @wheel.passive="takeOverReading" @touchstart.passive="takeOverReading"
            @pointerdown="takeOverReading" @keydown="takeOverReading">
            <div class="thread-virtual" :style="{ height: `${threadTotalSize}px` }">
              <div v-if="threadEntries[0]?.day" class="day-divider first-day">
                <time :datetime="threadEntries[0].day.dateTime">{{ threadEntries[0].day.label }}</time>
              </div>
              <div
                v-for="{ key, index, start, row: entry, nextDay, grouped } in virtualThreadRows"
                :key="String(key)"
                :ref="measureThreadRow"
                class="thread-item"
                :class="{ grouped }"
                :data-index="index"
                :style="{ transform: `translateY(${start}px)` }"
              >
                <article
                  v-if="entry.systemText"
                  :data-message-id="entry.message.id"
                  :data-focused="entry.message.id === focusedMessageId || undefined"
                  :data-presentation="entry.systemPresentation || undefined"
                  class="message-row system"
                  :data-direction="entry.message.direction"
                  :data-ai-read="entry.aiRead === null ? undefined : String(entry.aiRead)"
                >
                  <p class="system-notice" :data-block="entry.systemPresentation === 'system' ? 'system' : 'notice'">
                    <AppIcon v-if="entry.systemPresentation !== 'system'" name="handWave" :size="14" />{{ entry.systemText }}
                    <time class="sr-only" :datetime="isoTime(entry.message.occurredAt)">{{ formatFullStamp(entry.message.occurredAt) }}</time>
                  </p>
                </article>
                <article
                  v-else
                  v-local-media="entry.message.localMedia && entry.voiceIndex < 0 ? entry.message : null"
                  :data-message-id="entry.message.id"
                  :data-focused="entry.message.id === focusedMessageId || undefined"
                  class="message-row"
                  :class="[entry.message.direction, { continuation: entry.continuation, 'by-agent': entry.byAgent }]"
                  :data-direction="entry.message.direction"
                  :data-author-role="entry.message.authorRole || undefined"
                  :data-delivery-state="entry.message.direction === 'outbound' ? entry.message.deliveryState || undefined : undefined"
                  :data-ai-read="entry.aiRead === null ? undefined : String(entry.aiRead)"
                >
                  <span
                    class="avatar message-avatar"
                    :class="[entry.byAgent ? 'avatar-agent' : `avatar-tone-${avatarTone(entry.message.senderName)}`, { 'avatar-actionable': canActOnSender(entry.message) }]"
                    @contextmenu="onAvatarContextmenu($event, entry.message)"
                    @touchstart.passive="onAvatarTouchStart($event, entry.message)"
                    @touchmove.passive="cancelAvatarPress"
                    @touchend="cancelAvatarPress"
                    @touchcancel="cancelAvatarPress"
                  >
                    <AppIcon v-if="entry.byAgent" name="bot" :size="16" />
                    <span v-else aria-hidden="true">{{ initials(entry.message.senderName) }}</span>
                    <img
                      v-if="entry.message.senderAvatarPath && !entry.byAgent"
                      :key="avatarKey(entry.message.senderAvatarPath)"
                      :src="avatarSource(entry.message.senderAvatarPath)"
                      :data-avatar-path="entry.message.senderAvatarPath"
                      :data-avatar-revision="avatarRevision(entry.message.senderAvatarPath)"
                      alt=""
                      loading="lazy"
                      decoding="async"
                      @load="imageLoaded"
                      @error="imageFailed"
                    >
                  </span>
                  <div class="message-block">
                    <p class="message-meta" :class="{ 'sr-only': entry.continuation && conversationView !== 'sms', 'sms-meta': conversationView === 'sms' }">
                      <span class="message-sender">{{ senderLabel(entry.message) }}</span>
                      <span v-if="entry.byAgent" class="role-chip"><AppIcon name="bot" :size="12" />代你发送</span>
                      <button
                        v-if="conversationView === 'sms' && messageLineNumber(entry.message)"
                        type="button" class="message-channel sms-source-label sms-line-copy"
                        :data-conversation-id="entry.message.conversationId" title="复制本方号码"
                        :aria-label="`复制本方号码，${messageChannel(entry.message)}`"
                        @click="copyNumber(messageLineNumber(entry.message)!)"
                      >{{ messageChannel(entry.message) }}</button>
                      <span
                        v-else-if="conversationView === 'sms' || (selectedContact && entry.message.channelLabel)"
                        class="message-channel channel-tone"
                        :class="conversationView === 'sms' ? 'sms-source-label' : `tone-${channelTone(normalizeChannelLabel(entry.message.channelLabel || ''))}`"
                        :data-conversation-id="entry.message.conversationId"
                      >{{ messageChannel(entry.message) }}</span>
                      <time
                        :datetime="isoTime(entry.message.occurredAt)"
                        :title="formatFullStamp(entry.message.occurredAt)"
                      >{{ formatClock(entry.message.occurredAt) }}</time>
                    </p>
                    <div
                      :class="entry.imagesOnly ? 'images-only' : ['message-bubble', { bare: entry.bare }]"
                      :title="entry.continuation ? formatFullStamp(entry.message.occurredAt) : undefined"
                      @contextmenu="onBubbleContextmenu($event, entry.message)"
                    >
                      <blockquote v-if="entry.message.reply" class="block-quote" data-block="reply-quote">
                        <AppIcon class="quote-icon" name="quote" :size="14" />
                        <span class="quote-copy">
                          <span class="quote-author">引用内容</span>
                          <span class="quote-text">
                            <template v-if="entry.message.reply.sourceExpired">原消息内容已失效</template>
                            <template v-else>
                              {{ entry.message.reply.sourceText || '引用了一条消息' }}<template v-if="entry.message.reply.sourceTextTruncated">…</template>
                            </template>
                          </span>
                        </span>
                      </blockquote>
                      <template v-for="(block, blockIndex) in entry.blocks" :key="blockIndex">
                        <p v-if="block.type === 'text'" class="block-text">
                          <template v-for="(part, partIndex) in textParts(block.text)" :key="partIndex">
                            <img v-if="part.type === 'face'" class="qq-face" :src="appPath(`/qq-faces/s${part.id}.png`)"
                              :alt="`[${part.name}]`" :title="part.name" draggable="false" loading="lazy" decoding="async">
                            <template v-else>{{ part.text }}</template>
                          </template>
                        </p>
                        <blockquote v-else-if="block.type === 'quote'" class="block-quote" data-block="quote">
                          <AppIcon class="quote-icon" name="quote" :size="14" />
                          <span class="quote-copy">
                            <span v-if="block.author" class="quote-author">{{ block.author }}</span>
                            <span class="quote-text">{{ block.text || '引用了一条消息' }}</span>
                          </span>
                        </blockquote>
                        <div v-else-if="block.type === 'card'" class="block-card" :class="`card-${block.kind}`" data-block="card" :data-card-kind="block.kind">
                          <span v-if="block.source" class="card-source"><AppIcon :name="CARD_ICONS[block.kind]" :size="14" />{{ block.source }}</span>
                          <strong class="card-title">{{ block.title || block.label }}</strong>
                          <span v-if="block.summary" class="card-summary">{{ block.summary }}</span>
                          <span class="card-type"><AppIcon :name="CARD_ICONS[block.kind]" :size="12" />{{ block.label }}</span>
                        </div>
                        <div v-else-if="block.type === 'money'" class="block-money" :class="`money-${block.kind}`" data-block="money" :data-money-kind="block.kind">
                          <span class="money-main">
                            <span class="money-icon"><AppIcon :name="MONEY_ICONS[block.kind]" :size="18" /></span>
                            <span class="money-copy">
                              <strong>{{ block.amount || block.summary || block.label }}</strong>
                              <small v-if="block.amount && block.summary">{{ block.summary }}</small>
                            </span>
                          </span>
                          <span class="money-foot">{{ block.label }}<template v-if="block.status"> · {{ block.status }}</template></span>
                        </div>
                        <p v-else-if="block.type === 'notice'" class="block-notice" data-block="notice"><AppIcon name="handWave" :size="14" />{{ block.text }}</p>
                        <VoiceMessage
                          v-else-if="block.type === 'media' && block.kind === 'voice' && blockIndex === entry.voiceIndex"
                          :file="entry.voiceFile" :label="block.label"
                          :fetch-voice="canFetchMedia(entry.message, 'voice') ? signal => fetchVoice(entry.message.id, signal) : undefined"
                          :unavailable="entry.message.localMedia ? '设备不可用' : undefined"
                        />
                        <span v-else class="block-media" data-block="media" :data-media-kind="block.kind">
                          <AppIcon :name="MEDIA_ICONS[block.kind]" :size="14" />{{ block.label }}
                          <button
                            v-if="canFetchMedia(entry.message, block.kind)"
                            type="button"
                            class="media-fetch"
                            :disabled="fetchingMessageIds.has(entry.message.id)"
                            :title="entry.message.localMedia ? '从接入节点取回，不打开会话' : '打开原会话取回内容，会把该会话标为已读'"
                            @click="fetchMedia(entry.message)"
                          >{{ fetchingMessageIds.has(entry.message.id) ? (entry.message.localMedia ? '加载中' : '取回中') : '取回' }}</button>
                        </span>
                      </template>
                      <div v-for="file in entry.attachments" :key="file.id" class="attachment"
                        :class="{ picture: isImage(file), sticker: isSticker(file) }" @dragstart="onAttachmentDragStart($event, file)">
                        <img
                          v-if="isImage(file)"
                          class="attachment-image"
                          :class="{ 'attachment-image-sticker': isSticker(file) }"
                          :src="filePath(file)"
                          :alt="isSticker(file) ? 'QQ 表情' : file.fileName"
                          v-bind="mediaSizes.get(file.id)"
                          loading="lazy"
                          decoding="async"
                          @load="rememberMediaSize(file, $event)"
                          @error="mediaSizes.delete(file.id)"
                        >
                        <video v-else-if="isVideo(file)" class="attachment-video" :src="filePath(file)" controls preload="metadata"
                          v-bind="mediaSizes.get(file.id)" @loadedmetadata="rememberMediaSize(file, $event)" @error="mediaSizes.delete(file.id)" />
                        <VoiceMessage v-else-if="isAudio(file)" :file="file" />
                        <a v-else-if="file.downloadable" class="attachment-link" :href="filePath(file)" :download="file.fileName">
                          <span class="file-icon"><AppIcon name="document" :size="18" /></span>
                          <span class="file-copy"><strong>{{ file.fileName }}</strong><small>{{ formatBytes(file.sizeBytes) }}</small></span>
                          <AppIcon class="file-action" name="download" :size="16" />
                        </a>
                        <span v-else class="attachment-link pending">
                          <span class="file-icon"><AppIcon name="document" :size="18" /></span>
                          <span class="file-copy"><strong>{{ file.presentation === 'sticker' ? 'QQ 表情' : file.fileName }}</strong><small>等待上传</small></span>
                        </span>
                        <div v-if="file.downloadable && isImage(file) && mediaSizes.has(file.id)" class="picture-actions">
                          <button v-if="file.mimeType === 'image/gif'" type="button" aria-label="重新播放 GIF" title="重新播放 GIF" @click="replayGif($event, file)">
                            <AppIcon name="refresh" :size="16" />
                          </button>
                          <button
                            v-if="canFavorite(file)" type="button" class="attachment-favorite"
                            :title="favoritedAttachmentIds.has(file.id) ? '已收藏' : '收藏'"
                            :aria-label="favoritedAttachmentIds.has(file.id) ? '已收藏' : '收藏'"
                            :disabled="favoritedAttachmentIds.has(file.id)"
                            @click="favoriteAttachment(file)"
                          >
                            <AppIcon v-if="favoritedAttachmentIds.has(file.id)" name="check" :size="16" />
                            <svg v-else width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-linejoin="round" aria-hidden="true">
                              <path d="m8 1 2.1 4.6 5 .6-3.7 3.4 1 5L8 12l-4.4 2.6 1-5L.9 6.2l5-.6Z" />
                            </svg>
                          </button>
                          <a :href="filePath(file) + '?download=1'" :download="file.fileName" aria-label="下载图片" title="下载图片">
                            <AppIcon name="download" :size="16" />
                          </a>
                        </div>
                      </div>
                    </div>
                    <p v-if="entry.delivery || entry.aiRead" class="message-status">
                      <span v-if="entry.delivery" class="message-delivery-state" :class="`tone-${entry.delivery.tone}`"><AppIcon :name="entry.delivery.icon" :size="12" />{{ entry.delivery.label }}</span>
                      <button
                        v-if="entry.message.retryable || entry.message.deliveryState === 'local_failed' || entry.message.deliveryState === 'local_paused'"
                        type="button"
                        class="message-retry"
                        :disabled="retryingMessageIds.has(entry.message.id)"
                        @click="entry.message.deliveryState === 'local_failed' || entry.message.deliveryState === 'local_paused' ? retryLocalSend(entry.message) : retrySend(entry.message)"
                      ><AppIcon name="refresh" :size="12" />{{ entry.message.deliveryState === 'local_paused' ? '继续发送' : '重试' }}</button>
                      <button
                        v-if="entry.message.deliveryState === 'local_failed' || entry.message.deliveryState === 'local_paused'"
                        type="button" class="message-retry" @click="removeLocalSend(entry.message)"
                      >移除</button>
                      <button v-if="entry.message.deliveryState === 'local_uploading'" type="button" class="message-retry" @click="cancelUploading(entry.message)">取消发送</button>
                      <span v-if="entry.aiRead" class="message-ai-read"><AppIcon name="eye" :size="12" />AI 已读</span>
                    </p>
                  </div>
                </article>
                <div v-if="nextDay" class="day-divider">
                  <time :datetime="nextDay.dateTime">{{ nextDay.label }}</time>
                </div>
              </div>
            </div>

            <div v-if="!threadEntries.length && !detailLoading" class="empty-state thread-empty">
              <span class="empty-glyph"><AppIcon name="chat" :size="22" /></span>
              <p>{{ hasKnownConversationActivity ? '消息内容尚未同步' : '暂无消息' }}</p>
            </div>
            <div v-if="detailLoading" class="loading-overlay"><span class="spinner" /></div>
          </div>
          <MessageTimeline v-if="snapshot.messages.length" ref="timeline"
            :key="[threadKey(selectedId), ...(selectedContact?.conversationIds || [])].join('|')"
            :connector-id="smsSourceId"
            :api="api" :channel="conversationView" :conversation="selectedId" :contact="selectedContactId"
            :messages="snapshot.messages" :revision="timelineRevision"
            :partial="!!timelineRevision || historicalThread || snapshot.hasMoreMessages" :active-at="readingTime"
            :scrolling="threadVirtualizer.isScrolling && !threadVirtualizer.isAtEnd()"
            @locate="locateHour" />
          <div v-if="showLatest && !detailLoading" class="thread-history-bar">
            <FluentButton type="button" tone="subtle" @click="backToLatest">
              <span aria-hidden="true">↓</span> 返回最新
            </FluentButton>
          </div>
          <div v-if="historyError" class="history-retry" role="alert">
            <button type="button" class="panel-button" @click="loadHistory(historyError)">历史消息加载失败，点击重试</button>
          </div>
        </div>

        <footer class="composer">
          <div v-if="selectedConversationConnector?.kind === 'sms' && canSendText" class="sms-sender" role="status">
            <strong>{{ sourceName(selectedConversationConnector) }}</strong>
            <span v-if="!selectedConversationConnector.capabilities.includes('start_sms')">仅回复已有短信。Mac 由系统选卡，发送前请在「信息」中确认会话线路。</span>
            <span v-else>由此卡发送，可能产生短信费。</span>
          </div>
          <div v-if="composerQueue[0]?.failed" class="queue-blocked" role="status">
            <AppIcon name="warning" :size="14" />
            <span>{{ composerQueue[0].paused ? '已暂停' : composerQueue[0].uploads ? '附件上传失败' : '未确认提交' }} · {{ composerQueue.length }} 条待处理</span>
            <button type="button" class="message-retry" @click="retryLocalSend(composerQueue[0])">{{ composerQueue[0].paused ? '继续发送' : '重试' }}</button>
            <button type="button" class="message-retry" @click="removeLocalSend(composerQueue[0])">移除首条</button>
          </div>
          <div v-if="staged.length" class="staged-files" aria-label="待发送附件">
            <template v-for="(file, index) in staged" :key="file.id">
              <div v-if="file.mimeType?.startsWith('audio/')" class="staged-voice">
                <VoiceMessage :file="file.ready || file" :preview="file.source" />
                <span v-if="file.pending" class="spinner small" aria-label="正在上传" />
                <button type="button" :aria-label="`移除附件 ${file.fileName}`" title="移除录音" @click="removeStaged(index)">
                  <AppIcon name="dismiss" :size="14" />
                </button>
              </div>
              <button
                v-else type="button"
                :aria-label="`移除附件 ${file.fileName}`"
                :title="file.error || `移除 ${file.fileName}`"
                @click="removeStaged(index)"
              >
                <span v-if="file.pending" class="spinner small" aria-label="正在上传" />
                <AppIcon v-else :name="file.error ? 'warning' : 'document'" :size="14" />
                <span>{{ file.fileName }}</span>
                <AppIcon class="staged-remove" name="dismiss" :size="12" />
              </button>
              <button v-if="file.error" type="button" :title="file.error" @click="startUpload(file, selectedConversation)">上传失败，重试</button>
            </template>
          </div>
          <div class="compose-surface" :class="{ disabled: !canSendText }">
            <div v-if="mentionPicker && mentionCandidates.length" class="mention-popover" role="listbox" aria-label="提及成员">
              <button
                v-for="(name, index) in mentionCandidates"
                :key="name"
                type="button"
                role="option"
                :aria-selected="index === mentionIndex"
                :class="{ active: index === mentionIndex }"
                @mousedown.prevent
                @click="chooseMention(name)"
              >{{ name }}</button>
            </div>
            <textarea
              ref="composerInput"
              v-model="draft"
              :disabled="!canSendText"
              :maxlength="maxTextLength"
              :placeholder="canSendText ? `回复 ${composerName}` : '此接入仅接收消息'"
              :aria-label="`回复 ${composerName}`"
              rows="2"
              @keydown="onComposerKeydown"
              @paste="onComposerPaste"
              @input="updateMentionPicker"
              @click="updateMentionPicker"
              @blur="mentionPicker = null"
            />
            <div class="compose-toolbar">
              <label v-if="selectedContact && sendTargetOptions.length > 1" class="send-target">
                <span class="sr-only">发送渠道</span>
                <select :value="selectedId" @change="chooseSendTarget(($event.target as HTMLSelectElement).value)">
                  <option v-for="option in sendTargetOptions" :key="option.id" :value="option.id">{{ option.label }}</option>
                </select>
              </label>
              <label
                class="quiet-button attachment-button"
                :class="{ disabled: !canSendFiles || staged.length >= 10 }"
                title="添加附件"
              >
                <AppIcon name="attach" :size="18" />
                <input
                  type="file"
                  multiple
                  aria-label="添加附件"
                  :accept="fileAccept"
                  :disabled="!canSendFiles || staged.length >= 10"
                  @change="uploadFiles"
                >
              </label>
              <MediaCapture
                :key="selectedId"
                :audio="canSendFiles && supportsAttachment(selectedConversation?.capabilities ?? [], 'audio/webm', 'a.webm')"
                :video="canSendFiles && supportsAttachment(selectedConversation?.capabilities ?? [], 'video/webm', 'a.webm')"
                :disabled="staged.length >= 10"
                :max-bytes="deviceConversation ? 10 * 1024 * 1024 : null"
                @captured="(file) => stageFiles([file])"
                @failed="notify"
              />
              <div v-if="canSendImages" ref="stickerPicker" class="sticker-picker">
                <button
                  type="button"
                  class="quiet-button sticker-toggle"
                  title="表情"
                  aria-label="表情"
                  aria-haspopup="dialog"
                  :aria-expanded="stickerOpen"
                  @click="toggleStickers"
                >
                  <AppIcon name="sticker" :size="18" />
                </button>
                <div v-if="stickerOpen" class="sticker-popover" role="dialog" aria-label="表情">
                  <div class="sticker-tabs" role="tablist">
                    <button
                      type="button"
                      role="tab"
                      :aria-selected="stickerTab === FAVORITES"
                      :class="{ active: stickerTab === FAVORITES }"
                      @click="stickerTab = FAVORITES"
                    >收藏</button>
                    <button
                      v-for="pack in stickerPacks"
                      :key="pack.id"
                      type="button"
                      role="tab"
                      :aria-selected="stickerTab === pack.id"
                      :class="{ active: stickerTab === pack.id }"
                      @click="stickerTab = pack.id"
                    >{{ pack.name }}</button>
                    <button type="button" class="sticker-manage" @click="openPackManager">管理</button>
                  </div>
                  <span v-if="stickersLoading && !stickersLoaded" class="sticker-state"><span class="spinner small" />正在加载</span>
                  <span v-else-if="stickersFailed && !stickersLoaded" class="sticker-state">
                    加载失败 <button type="button" class="sticker-retry" @click="loadStickers">重试</button>
                  </span>
                  <span v-else-if="!visibleStickers.length" class="sticker-state">
                    {{ stickerTab === FAVORITES ? '还没有收藏' : '这个系列还没有图片' }}
                  </span>
                  <div v-else class="sticker-grid">
                    <button
                      v-for="sticker in visibleStickers"
                      :key="sticker.id"
                      type="button"
                      class="sticker-item"
                      :aria-label="`发送表情 ${sticker.fileName}`"
                      @click="pickSticker(sticker)"
                    >
                      <img :src="sticker.path" :alt="sticker.fileName" loading="lazy">
                    </button>
                  </div>
                </div>
              </div>
              <div v-if="packManageOpen" class="pack-dialog-backdrop" @pointerdown.self="packManageOpen = false">
                <div class="pack-dialog" role="dialog" aria-modal="true" aria-label="系列管理">
                  <header>
                    <strong>系列管理</strong>
                    <button type="button" class="quiet-button" aria-label="关闭" @click="packManageOpen = false">
                      <AppIcon name="dismiss" :size="12" />
                    </button>
                  </header>
                  <form class="pack-create" @submit.prevent="createStickerPack">
                    <input v-model="newPackName" maxlength="20" placeholder="新系列名称" aria-label="新系列名称">
                    <button type="submit" :disabled="packBusy || !newPackName.trim()">新建</button>
                  </form>
                  <ul class="pack-list">
                    <li :class="{ active: managedPackId === FAVORITES }">
                      <button type="button" class="pack-name" @click="selectManagedPack(FAVORITES)">
                        收藏 <small>{{ stickerFavorites.length }}</small>
                      </button>
                    </li>
                    <li v-for="pack in stickerPacks" :key="pack.id" :class="{ active: pack.id === managedPackId }">
                      <button type="button" class="pack-name" @click="selectManagedPack(pack.id)">
                        {{ pack.name }} <small>{{ pack.images.length }}</small>
                      </button>
                      <button type="button" :disabled="packBusy" :aria-label="`上移 ${pack.name}`" @click="moveStickerPack(pack.id, -1)">上移</button>
                      <button type="button" :disabled="packBusy" :aria-label="`下移 ${pack.name}`" @click="moveStickerPack(pack.id, 1)">下移</button>
                    </li>
                  </ul>
                  <section class="pack-detail">
                    <form v-if="managedPack" class="pack-create" @submit.prevent="renameStickerPack">
                      <input v-model="renamedPackName" maxlength="20" aria-label="系列名称">
                      <button type="submit" :disabled="packBusy || !renamedPackName.trim() || renamedPackName.trim() === managedPack.name">重命名</button>
                      <button type="button" class="danger" :disabled="packBusy" @click="deleteStickerPack">删除</button>
                    </form>
                    <div v-if="managedImages.length" class="sticker-grid">
                      <button
                        v-for="image in managedImages"
                        :key="image.id"
                        type="button"
                        class="pack-image"
                        :class="{ selected: image.id === selectedImageId }"
                        :aria-pressed="image.id === selectedImageId"
                        :aria-label="image.fileName"
                        @click="selectedImageId = image.id === selectedImageId ? '' : image.id"
                      >
                        <img :src="image.path" :alt="image.fileName" loading="lazy">
                      </button>
                    </div>
                    <p v-else class="sticker-state">{{ managedPack ? '这个系列还没有图片' : '还没有收藏' }}</p>
                    <div v-if="selectedImage" class="pack-image-actions">
                      <template v-if="managedPack">
                        <button type="button" :disabled="packBusy" @click="shiftPackImage(-1)">前移</button>
                        <button type="button" :disabled="packBusy" @click="shiftPackImage(1)">后移</button>
                        <button type="button" :disabled="packBusy" @click="favoritePackImage">收藏</button>
                        <select v-if="moveTargets.length" :disabled="packBusy" aria-label="移到系列" @change="movePackImage">
                          <option value="">移到…</option>
                          <option v-for="pack in moveTargets" :key="pack.id" :value="pack.id">{{ pack.name }}</option>
                        </select>
                      </template>
                      <button type="button" class="danger" :disabled="packBusy" @click="removePackImage">{{ managedPack ? '移除' : '取消收藏' }}</button>
                    </div>
                    <label class="pack-add">
                      添加图片
                      <input type="file" multiple accept="image/png,image/jpeg,image/gif,image/webp" :disabled="packBusy" @change="addPackImages">
                    </label>
                  </section>
                </div>
              </div>
              <span v-if="!canSendFiles && canSendText" class="capability-hint">此会话不支持发送附件</span>
              <span
                v-if="canSendText && draft.length > maxTextLength * 0.8"
                class="char-count"
                aria-live="polite"
              >{{ draft.length }}/{{ maxTextLength }}</span>
              <FluentButton class="accent-button" tone="primary" type="button" :disabled="!canSend" @mousedown.prevent @click="send">
                <AppIcon name="send" :size="16" /><span>发送</span>
              </FluentButton>
            </div>
          </div>
        </footer>
      </template>

      <div v-else class="empty-state welcome-state">
        <span class="empty-glyph"><AppIcon name="chat" :size="22" /></span>
        <p>选择一个会话</p>
      </div>
    </section>

    <MessageSearch
      v-if="searchOpen"
      :api="api"
      :channel="conversationView"
      :source="smsSource"
      :seed="searchOpen === 'all' ? conversationSearch : ''"
      :scope="searchOpen === 'conversation' ? searchScope : undefined"
      @close="searchOpen = ''"
      @locate="(conversation, messageId) => openTerminal({ view: conversationView, connectorId: smsSourceId, conversation, messageId })"
    />
    <ConversationFiles
      v-if="selectedConversation && qqGroupFilesAvailable"
      :key="selectedConversation.id"
      :open="conversationFilesOpen"
      :conversation="selectedConversation.id"
      :api="api"
      :native-available="!!selectedConversationConnector?.native"
      @close="conversationFilesOpen = false"
      @locate="(id) => { conversationFilesOpen = false; focusThreadMessage(id) }"
      @native="conversationFilesOpen = false; showNativeView(selectedConversationConnector)"
    />
    <MailView
      v-if="mailMounted"
      v-show="showMail && !showInstances && !showFiltered"
      class="mail-pane"
      :api="api"
      :accounts="mail"
      :conversations="mailConversations"
      :standalone="standaloneMail"
      :visible="showMail && !showInstances && !showFiltered"
      :route="mailRoute"
      :contacts="contactsWithChannels"
      :link-contact="linkMailContact"
      @open-conversation="openLinkedConversation"
      @notifications="showConnectorManagement"
      @notify="notify"
      @changed="refreshLoop?.wake()"
    />

    <section v-if="showFiltered" class="instances-pane" aria-label="已过滤">
      <header class="instances-header">
        <button class="quiet-button" type="button" aria-label="返回收件箱" title="返回收件箱" @click="showFiltered = false">
          <AppIcon name="back" :size="18" />
        </button>
        <div>
          <h1>已过滤</h1>
          <p>{{ snapshot.filteredCount }} 条消息被规则拦下，不进入收件箱和 AI 队列</p>
        </div>
      </header>
      <ul class="filtered-list">
        <li v-for="message in filteredMessages" :key="message.id" class="filtered-item">
          <div class="filtered-head">
            <strong>{{ message.senderName }}</strong>
            <span class="channel-tag channel-tone" :class="`tone-${channelTone(normalizeChannelLabel(message.channelLabel))}`">{{ normalizeChannelLabel(message.channelLabel) }}<template v-if="smsConnectors.some((item) => item.id === message.connectorId)"> · {{ message.accountLabel }}</template></span>
            <span class="filtered-rule">{{ filterRuleLabel(message) }}</span>
            <time :datetime="isoTime(message.occurredAt)" :title="formatFullStamp(message.occurredAt)">{{ relativeAge(message.occurredAt) }}</time>
          </div>
          <p class="filtered-body">{{ message.body }}</p>
          <div class="filtered-actions">
            <FluentButton type="button" tone="subtle" @click="restoreFiltered(message, false)">恢复</FluentButton>
            <FluentButton type="button" tone="subtle" @click="restoreFiltered(message, true)">恢复并加入白名单</FluentButton>
          </div>
        </li>
      </ul>
      <div v-if="!filteredMessages.length && !filteredLoading" class="empty-state">
        <span class="empty-glyph"><AppIcon name="filter" :size="22" /></span>
        <p>没有被过滤的消息</p>
      </div>
      <div v-if="filteredLoading && !filteredMessages.length" class="loading-state"><span class="spinner" />正在载入</div>
    </section>

    <section v-if="showInstances" class="instances-pane" aria-label="接入管理">
      <header class="instances-header">
        <button class="quiet-button" type="button" aria-label="返回收件箱" title="返回收件箱" @click="showInstances = false">
          <AppIcon name="back" :size="18" />
        </button>
        <div>
          <h1>接入管理</h1>
          <p>{{ snapshot.connectors.length }} 个账号 · {{ connectorCounts.online }} 个在线<span v-if="connectorCounts.busy"> · {{ connectorCounts.busy }} 个忙</span><span v-if="connectorCounts.fault"> · {{ connectorCounts.fault }} 个故障</span><span v-if="connectorCounts.offline"> · {{ connectorCounts.offline }} 个离线</span></p>
        </div>
        <a class="license-link" :href="appPath('/vendor/fluent/NOTICE')" target="_blank" rel="noreferrer">许可</a>
      </header>
      <section class="push-panel" aria-label="手机通知">
        <h2>手机通知</h2>
        <p v-if="iosNeedsInstall">iPhone 需要先在 Safari 中点“分享”，选择“添加到主屏幕”，再从主屏幕图标打开本应用后开启通知。</p>
        <p v-else-if="!pushSupported">当前浏览器不支持推送通知。</p>
        <template v-else>
          <p>
            {{ pushEnabled ? '本设备已开启，新邮件、私聊和被提及的群聊消息会推送到这里。' : '本设备未开启。' }}
            <span v-if="pushDevices.length">已登记 {{ pushDevices.length }} 台设备：{{ pushDevices.map((device) => device.label).join('、') }}。</span>
          </p>
          <div class="push-actions">
            <FluentButton v-if="!pushEnabled" class="accent-button" tone="primary" type="button" :disabled="pushBusy" @click="enablePush">开启通知</FluentButton>
            <FluentButton v-else type="button" :disabled="pushBusy" @click="disablePush">关闭通知</FluentButton>
            <FluentButton type="button" :disabled="pushBusy || !pushDevices.length" @click="sendTestPush">发送测试通知</FluentButton>
          </div>
        </template>
      </section>
      <MailAccountsPanel :accounts="mail" @notify="notify" />
      <div class="instance-grid">
        <article
          v-for="connector in snapshot.connectors"
          :key="connector.id"
          class="instance-card"
          :class="connector.state"
          :data-connector-id="connector.id"
          :data-state="connector.state"
        >
          <header>
            <span class="instance-glyph channel-tone" :class="`tone-${channelTone(channelLabel(connector))}`" aria-hidden="true">
              <AppIcon v-if="channelIcon(channelLabel(connector))" :name="channelIcon(channelLabel(connector))!" :size="18" />
              <template v-else>{{ channelGlyph(channelLabel(connector)) }}</template>
            </span>
            <div class="instance-heading">
              <p>{{ channelLabel(connector) }}</p>
              <h2>{{ sourceName(connector) }}</h2>
            </div>
            <span class="status-pill" :class="connector.state">
              <span class="presence-dot" :class="connector.state" />{{ statusLabel(connector.state) }}
            </span>
          </header>
          <p v-if="connector.lastSeenAt" class="instance-seen">
            <AppIcon :name="statusIcon(connector.state)" :size="14" />
            最近活动
            <time :datetime="isoTime(connector.lastSeenAt)" :title="formatFullStamp(connector.lastSeenAt)">{{ relativeAge(connector.lastSeenAt) }}</time>
          </p>
          <dl>
            <dt>账号</dt><dd>{{ connector.accountLabel }}
              <button v-if="connector.phoneNumber" type="button" class="header-text-button" @click="copyNumber(connector.phoneNumber)">复制号码</button>
            </dd>
            <dt>渠道</dt><dd>{{ channelLabel(connector) }}</dd>
            <dt>ID</dt><dd class="mono">{{ connector.id }}</dd>
            <dt>模式</dt><dd>{{ modeLabel(connector.mode) }}<span v-if="modeLabel(connector.mode) !== connector.mode" class="mono mode-code">{{ connector.mode }}</span></dd>
            <dt>能力</dt>
            <dd class="capability-list">
              <span
                v-for="group in capabilityGroups(connector.capabilities)"
                :key="group.id"
                class="capability-group"
                :class="`is-${group.id}`"
              >
                <span class="capability-group-label">{{ group.label }}</span>
                <span v-for="capability in group.items" :key="capability" class="capability-chip">{{
                  group.id === 'other' ? capLabel(capability) : capLabel(capability).replace(/^[收发]/, '')
                }}</span>
              </span>
              <span v-if="!connector.capabilities.length" class="capability-chip">未声明</span>
            </dd>
          </dl>
          <div class="instance-settings">
            <label class="setting-row">
              <span>AI 权限</span>
              <select :value="connector.agentAccess" @change="setAgentAccess(connector, $event)">
                <option value="none">不可见</option>
                <option value="read">只读</option>
                <option value="send">可发送</option>
              </select>
            </label>
            <label class="setting-row">
              <span>IRIS 发送</span>
              <select :value="connector.providerSend" @change="setProviderSend(connector, $event)">
                <option value="deny">只读（禁止发送）</option>
                <option value="approval">需要批准</option>
                <option value="allow">允许</option>
              </select>
            </label>
            <label class="setting-row">
              <span>始终安静</span>
              <input type="checkbox" :checked="connector.filter.alwaysQuiet" @change="setAlwaysQuiet(connector, $event)">
            </label>
            <details v-if="filterDrafts[connector.id]" class="filter-settings">
              <summary>消息过滤<span v-if="connector.filter.enabled" class="filter-on">已开启</span></summary>
              <label class="check-row"><input v-model="filterDrafts[connector.id].enabled" type="checkbox" @change="filterDrafts[connector.id].dirty = true">启用过滤</label>
              <label class="check-row"><input v-model="filterDrafts[connector.id].linkDrop" type="checkbox" @change="filterDrafts[connector.id].dirty = true">陌生人只发链接的私信</label>
              <label class="check-row"><input v-model="filterDrafts[connector.id].spamKeywords" type="checkbox" @change="filterDrafts[connector.id].dirty = true">垃圾关键词</label>
              <p class="setting-label">自定义规则</p>
              <div v-for="(rule, index) in filterDrafts[connector.id].customRules" :key="index" class="rule-row">
                <select v-model="rule.type" aria-label="规则类型" @change="filterDrafts[connector.id].dirty = true">
                  <option value="sender">发件人含</option>
                  <option value="body">正文含</option>
                  <option value="regex">正则</option>
                </select>
                <input v-model="rule.pattern" type="text" maxlength="200" aria-label="规则内容" @input="filterDrafts[connector.id].dirty = true">
                <button type="button" class="quiet-button" aria-label="删除规则" title="删除规则" @click="removeFilterRule(filterDrafts[connector.id], index)"><AppIcon name="dismiss" :size="12" /></button>
              </div>
              <button type="button" class="link-button" @click="addFilterRule(filterDrafts[connector.id])">添加规则</button>
              <p class="setting-label">白名单（每行一个发件人或会话 ID）</p>
              <textarea v-model="filterDrafts[connector.id].allowlistText" rows="3" aria-label="白名单" @input="filterDrafts[connector.id].dirty = true" />
              <FluentButton type="button" :disabled="!filterDrafts[connector.id].dirty" @click="saveFilter(connector)">保存</FluentButton>
            </details>
          </div>
          <footer class="instance-actions">
            <FluentButton
              class="instance-open-button"
              tone="subtle"
              type="button"
              :disabled="!snapshot.conversations.some((conversation) => conversation.connectorId === connector.id)"
              @click="selectFilter(connector.kind === 'qq' ? 'protocol:qq' : `channel:${channelLabel(connector)}`, connector.id)"
            ><span>查看此账号会话</span><AppIcon name="arrowRight" :size="14" /></FluentButton>
            <FluentButton
              v-if="connector.native"
              class="instance-open-button"
              tone="subtle"
              type="button"
              @click="showNativeView(connector)"
            ><span>远程视图</span><AppIcon name="arrowRight" :size="14" /></FluentButton>
          </footer>
        </article>
        <div v-if="!snapshot.connectors.length && !loading" class="empty-state">
          <span class="empty-glyph"><AppIcon name="plugDisconnected" :size="22" /></span>
          <p>尚无接入实例</p>
        </div>
      </div>
    </section>
  </main>

  <div
    v-if="avatarMenu"
    class="avatar-menu"
    role="menu"
    :style="{ left: `${avatarMenu.x}px`, top: `${avatarMenu.y}px` }"
  >
    <template v-if="canActOnSender(avatarMenu.message)">
      <button type="button" role="menuitem" @click="mentionSender">@TA</button>
      <button type="button" role="menuitem" @click="patSender">拍一拍</button>
      <button type="button" role="menuitem" @click="directChatSender">私聊</button>
    </template>
    <button v-else type="button" role="menuitem" @click="recallMessage">{{ avatarMenu.message.recallable ? '取消发送' : '撤回' }}</button>
  </div>
  <Transition name="toast">
    <div v-if="toast" class="toast" role="status">{{ toast }}</div>
  </Transition>
</FluentTheme>
</template>
