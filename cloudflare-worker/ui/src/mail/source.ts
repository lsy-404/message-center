import type {
  ComposeDraft,
  DraftOrigin,
  MailAttachment,
  Mailbox,
  MailDataSource,
  MailMessage,
  MailSummary,
  MailTag,
} from '@platform-kit/mail'
import { appPath } from '../base'
import { accountAddresses, type Api, type MailAccount } from './accounts'

type WireSummary = {
  id: string
  conversationId: string
  conversationIds?: string[]
  connectorId: string
  folder: string
  from: Mailbox
  to: Mailbox[]
  subject: string
  snippet: string
  date: string
  isRead: boolean
  isStarred: boolean
  hasAttachments: boolean
  deliveryState: string | null
  receivedBy: string[]
}

type WireMessage = WireSummary & {
  cc: Mailbox[]
  text: string
  html: string | null
  attachments: MailAttachment[]
  replyTo: string | null
  deliveredTo: string | null
  replyMessageId: string
  rawFileId: string | null
  imagesShown: boolean
}

/** The received message a reply answers; the worker sends replies through that message's conversation. */
export type MailReplyTarget = {
  messageId: string
  conversationId: string
  connectorId: string
  replyTo: string | null
  deliveredTo: string | null
}

type DraftRecord = {
  id: string
  draft: ComposeDraft
  savedAt: number
  reply: MailReplyTarget | null
  sendKey?: string
  sendFingerprint?: string
}

export const CONTACT_FOLDER_PREFIX = 'contact:'
const DRAFTS_KEY = 'message-center.mail-drafts'
const JSON_HEADERS = { 'content-type': 'application/json' }
const DELIVERY_TAGS: Record<string, MailTag> = {
  failed: { label: '发送失败', tone: 'danger' },
  uncertain: { label: '待复核', tone: 'warning' },
  queued: { label: '发送中', tone: 'neutral' },
}

function readDrafts(): DraftRecord[] {
  try {
    const value = JSON.parse(localStorage.getItem(DRAFTS_KEY) || '[]')
    return Array.isArray(value) ? value : []
  } catch {
    return []
  }
}

function writeDrafts(records: DraftRecord[]) {
  localStorage.setItem(DRAFTS_KEY, JSON.stringify(records))
}

function findDraft(id: string) {
  return readDrafts().find((record) => record.id === id) ?? null
}

function storeDraft(record: DraftRecord) {
  writeDrafts([record, ...readDrafts().filter((item) => item.id !== record.id)])
}

function dropDraft(id: string) {
  writeDrafts(readDrafts().filter((record) => record.id !== id))
}

function snippetOf(text: string) {
  return text.replace(/\s+/g, ' ').trim().slice(0, 200)
}

function draftMessage(record: DraftRecord): MailMessage {
  const draft = record.draft
  return {
    id: record.id, folder: 'drafts', from: { name: '', address: draft.from }, to: draft.to, cc: draft.cc, bcc: draft.bcc,
    subject: draft.subject, snippet: snippetOf(draft.text), date: record.savedAt, isRead: true, isStarred: false,
    hasAttachments: false, text: draft.text, html: draft.html || null, attachments: [], meta: draft.meta,
  }
}

export function createMailSource(api: Api, accounts: () => readonly MailAccount[]) {
  const targets = new Map<string, MailReplyTarget>()
  const identities = new Map<string, { conversationIds: string[], address: string }>()
  const rawFiles = new Map<string, string>()
  const imagesShown = new Set<string>()

  function summary(row: WireSummary): MailSummary {
    identities.set(row.id, {
      conversationIds: row.conversationIds?.length ? row.conversationIds : [row.conversationId],
      address: row.folder === 'sent' ? row.to[0]?.address ?? '' : row.from.address,
    })
    if (row.folder !== 'sent') {
      const known = targets.get(row.id)
      targets.set(row.id, {
        messageId: row.id, conversationId: row.conversationId, connectorId: row.connectorId,
        replyTo: known?.replyTo ?? null, deliveredTo: known?.deliveredTo ?? row.to[0]?.address ?? null,
      })
    }
    const tag = row.deliveryState ? DELIVERY_TAGS[row.deliveryState] : undefined
    const mailboxes: MailTag[] = row.receivedBy.length > 1 ? [{ label: `${row.receivedBy.length} 个邮箱`, tone: 'neutral' }] : []
    return {
      id: row.id, folder: row.folder, from: row.from, to: row.to, subject: row.subject, snippet: row.snippet,
      date: Date.parse(row.date) || 0, isRead: row.isRead, isStarred: row.isStarred, hasAttachments: row.hasAttachments,
      threadId: null, ...(tag || mailboxes.length ? { tags: [...(tag ? [tag] : []), ...mailboxes] } : {}),
    }
  }

  async function changeState(ids: string[], change: { isRead?: boolean, isStarred?: boolean, folder?: string }) {
    for (let index = 0; index < ids.length; index += 50) {
      await api('/api/mail/messages/state', {
        method: 'POST', headers: JSON_HEADERS, body: JSON.stringify({ ids: ids.slice(index, index + 50), ...change }),
      })
    }
  }

  function attachmentPath(messageId: string, attachmentId: string) {
    return appPath(`/api/mail/messages/${encodeURIComponent(messageId)}/attachments/${encodeURIComponent(attachmentId)}`)
  }

  function replyTargetOf(origin: DraftOrigin): MailReplyTarget | null {
    if (origin.mode !== 'reply' && origin.mode !== 'replyAll') return null
    return origin.source ? targets.get(origin.source.id) ?? null : null
  }

  const source: MailDataSource = {
    async list(query) {
      if (query.folder === 'drafts') {
        const needle = query.q.toLowerCase()
        const items = readDrafts()
          .filter((record) => !needle || [record.draft.subject, record.draft.text, ...record.draft.to.map((box) => box.address)]
            .join(' ').toLowerCase().includes(needle))
          .sort((a, b) => b.savedAt - a.savedAt)
          .map(draftMessage)
        return { items, nextCursor: null }
      }
      const contactConversation = query.folder.startsWith(CONTACT_FOLDER_PREFIX)
        ? query.folder.slice(CONTACT_FOLDER_PREFIX.length) : ''
      const params = new URLSearchParams({ folder: contactConversation ? 'all' : query.folder, limit: String(query.limit) })
      if (contactConversation) params.set('conversationId', contactConversation)
      if (query.q) params.set('q', query.q)
      if (query.cursor) params.set('cursor', query.cursor)
      const page = await api<{ items: WireSummary[], nextCursor: string | null }>(`/api/mail/messages?${params}`)
      return { items: page.items.map(summary), nextCursor: page.nextCursor }
    },

    async read(id) {
      const record = findDraft(id)
      if (record) return draftMessage(record)
      const row = await api<WireMessage>(`/api/mail/messages/${encodeURIComponent(id)}`)
      const message = summary(row)
      if (row.folder !== 'sent') {
        targets.set(id, {
          messageId: row.replyMessageId, conversationId: row.conversationId, connectorId: row.connectorId,
          replyTo: row.replyTo, deliveredTo: row.deliveredTo,
        })
      }
      if (row.rawFileId) rawFiles.set(id, row.rawFileId)
      if (row.imagesShown) imagesShown.add(id)
      else imagesShown.delete(id)
      return {
        ...message, cc: row.cc, bcc: [], text: row.text, html: row.html, attachments: row.attachments,
        deliveredTo: row.deliveredTo, hasRaw: Boolean(row.rawFileId),
      }
    },

    async update(ids, patch) {
      if (patch.muted !== undefined) throw new Error('mail_unsupported')
      await changeState(ids, { isRead: patch.isRead, isStarred: patch.isStarred })
    },

    async move(ids, folder) {
      await changeState(ids, { folder })
    },

    async remove(ids) {
      if (ids.every((id) => findDraft(id))) {
        for (const id of ids) dropDraft(id)
      } else if (ids.some((id) => findDraft(id))) {
        throw new Error('mail_unsupported')
      } else {
        await changeState(ids, { folder: 'trash' })
      }
    },

    attachmentUrl: attachmentPath,

    async attachmentBlob(messageId, attachmentId) {
      const response = await fetch(attachmentPath(messageId, attachmentId), { credentials: 'same-origin' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      return response.blob()
    },

    rawUrl(messageId) {
      const fileId = rawFiles.get(messageId)
      return fileId ? appPath(`/api/files/${encodeURIComponent(fileId)}`) : ''
    },

    async saveDraft(id, draft, origin) {
      const existing = id ? findDraft(id) : null
      const record: DraftRecord = {
        ...existing,
        id: id ?? `draft-${crypto.randomUUID()}`,
        draft: JSON.parse(JSON.stringify(draft)) as ComposeDraft,
        savedAt: Date.now(),
        reply: existing ? existing.reply : replyTargetOf(origin),
      }
      storeDraft(record)
      return { id: record.id }
    },

    async deleteDraft(id) {
      dropDraft(id)
    },

    async sendDraft(id) {
      const record = findDraft(id)
      if (!record) throw new Error('mail_draft_missing')
      const { draft } = record
      if (draft.to.length !== 1 || draft.cc.length || draft.bcc.length) throw new Error('mail_single_recipient')
      const to = draft.to[0].address
      const subject = draft.subject.trim()
      const body = draft.text.trim()
      // One key per distinct content, so resending after an unclear result is answered from the first attempt.
      const fingerprint = JSON.stringify([draft.from, to, subject, body, record.reply?.messageId ?? ''])
      if (!record.sendKey || record.sendFingerprint !== fingerprint) {
        record.sendKey = crypto.randomUUID()
        record.sendFingerprint = fingerprint
        storeDraft(record)
      }
      let result: { state: string, error?: string }
      if (record.reply) {
        result = await api('/api/messages/send', {
          method: 'POST', headers: JSON_HEADERS,
          body: JSON.stringify({
            conversationId: record.reply.conversationId, body, clientRequestId: record.sendKey,
            replyToMessageId: record.reply.messageId, fromAddress: draft.from, mailTo: to, mailSubject: subject,
          }),
        })
      } else {
        const from = draft.from.toLowerCase()
        const account = accounts().find((item) => accountAddresses(item).includes(from))
        if (!account) throw new Error('mail_from_not_allowed')
        result = await api('/api/mail/send', {
          method: 'POST', headers: JSON_HEADERS,
          body: JSON.stringify({ accountId: account.id, to, subject, body, fromAddress: from, idempotencyKey: record.sendKey }),
        })
      }
      if (result.state === 'sent') {
        dropDraft(id)
        return { sendAt: null }
      }
      throw new Error(result.state === 'manual_review' ? 'mail_delivery_uncertain' : result.error || 'mail_send_failed')
    },
  }

  return {
    source,
    identity(id: string) {
      return identities.get(id)
    },
    replyTarget(message: MailMessage): MailReplyTarget | null {
      return targets.get(message.id) ?? null
    },
    /** Whether the server loads this message's remote images without asking, as set by the image load mode. */
    imagesShown(id: string): boolean {
      return imagesShown.has(id)
    },
    draftReplyTarget(id: string): MailReplyTarget | null {
      return findDraft(id)?.reply ?? null
    },
  }
}
