<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import { appPath } from './base'

type EmailInfo = { subject: string, from: string, to: string, attachmentNames: string[], hasRaw: boolean }
type EmailContent = { html: string, text: string, cc: string[], hasRemoteImages: boolean }

const props = defineProps<{
  messageId: string
  senderName: string
  body: string
  occurredAt: string
  email: EmailInfo
}>()

const contentCache = new Map<string, EmailContent>()
const root = ref<HTMLElement | null>(null)
const frame = ref<HTMLIFrameElement | null>(null)
const content = ref<EmailContent | null>(contentCache.get(props.messageId) ?? null)
const remoteAllowed = ref(false)
const frameHeight = ref(120)
let observer: IntersectionObserver | null = null
let cleanupFrame: (() => void) | null = null

const subject = computed(() => props.email.subject || '(无主题)')
const sender = computed(() => props.senderName && props.senderName !== props.email.from
  ? `${props.senderName} <${props.email.from}>` : props.email.from)
const stamp = computed(() => {
  const date = new Date(props.occurredAt)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { hour12: false })
})

const plainText = computed(() => {
  const text = content.value?.html ? content.value.text : props.body || ''
  const prefix = props.email.subject ? `${props.email.subject}\n\n` : ''
  return prefix && text.startsWith(prefix) ? text.slice(prefix.length) : text
})

const segments = computed(() => {
  const lines = plainText.value.replace(/\r\n?/g, '\n').split('\n')
  const out: { quoted: boolean, text: string }[] = []
  lines.forEach((line, index) => {
    const quoted = /^\s*>/.test(line)
      || (/(wrote|写道)[:：]\s*$/.test(line) && /^\s*>/.test(lines[index + 1] ?? ''))
    const last = out[out.length - 1]
    if (last && last.quoted === quoted) last.text += `\n${line}`
    else out.push({ quoted, text: line })
  })
  return out
})

const frameDocument = computed(() => {
  const html = content.value?.html
  if (!html) return ''
  const cleaned = html
    .replace(/<(script|iframe|object|embed|form|base)\b[\s\S]*?(<\/\1>|$)/gi, '')
    .replace(/<(meta|link|base)\b[^>]*>/gi, '')
  const images = remoteAllowed.value ? 'img-src data: https: http:' : 'img-src data:'
  return `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">`
    + `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; ${images}; style-src 'unsafe-inline'; font-src data:">`
    + `<base target="_blank"><style>html,body{margin:0}body{padding:12px 14px;background:#fff;color:#202124;`
    + `font:14px/1.55 -apple-system,"Segoe UI","PingFang SC",sans-serif;overflow-wrap:anywhere}`
    + `img{max-width:100%;height:auto}table{max-width:100%}a{color:#0f548c}</style>${cleaned}`
})

async function load() {
  if (content.value || !props.email.hasRaw) return
  try {
    const response = await fetch(appPath(`/api/messages/${encodeURIComponent(props.messageId)}/email`), { credentials: 'same-origin' })
    if (!response.ok) return
    const value = await response.json() as EmailContent
    contentCache.set(props.messageId, value)
    content.value = value
  } catch {
    // The stored plain text stays on screen when the raw message cannot be fetched.
  }
}

function fit() {
  const doc = frame.value?.contentDocument
  if (!doc) return
  frameHeight.value = Math.max(60, doc.documentElement.scrollHeight)
  if (!cleanupFrame) {
    const refit = () => { frameHeight.value = Math.max(60, doc.documentElement.scrollHeight) }
    doc.addEventListener('load', refit, true)
    cleanupFrame = () => doc.removeEventListener('load', refit, true)
  }
}

function frameLoaded() {
  cleanupFrame?.()
  cleanupFrame = null
  fit()
}

onMounted(() => {
  if (content.value || !props.email.hasRaw) return
  if (typeof IntersectionObserver === 'undefined' || !root.value) { void load(); return }
  observer = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return
    observer?.disconnect()
    observer = null
    void load()
  }, { rootMargin: '300px' })
  observer.observe(root.value)
})

onBeforeUnmount(() => {
  observer?.disconnect()
  cleanupFrame?.()
})
</script>

<template>
  <article ref="root" class="email-card">
    <header class="email-head">
      <h3 class="email-subject">{{ subject }}</h3>
      <dl class="email-meta">
        <div><dt>发件人</dt><dd>{{ sender }}</dd></div>
        <div>
          <dt>收件人</dt>
          <dd>{{ email.to }}<template v-if="content?.cc.length"> · 抄送 {{ content.cc.join('、') }}</template></dd>
        </div>
        <div v-if="stamp"><dt>时间</dt><dd>{{ stamp }}</dd></div>
      </dl>
    </header>
    <p v-if="content?.html && content.hasRemoteImages && !remoteAllowed" class="email-notice">
      已阻止远程图片
      <button type="button" @click="remoteAllowed = true">加载</button>
    </p>
    <iframe
      v-if="content?.html"
      ref="frame"
      class="email-frame"
      title="邮件正文"
      sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"
      referrerpolicy="no-referrer"
      :srcdoc="frameDocument"
      :style="{ height: `${frameHeight}px` }"
      @load="frameLoaded"
    />
    <div v-else class="email-text">
      <template v-for="(segment, index) in segments" :key="index">
        <details v-if="segment.quoted" class="email-quoted">
          <summary>显示引用内容</summary>
          <p>{{ segment.text }}</p>
        </details>
        <p v-else>{{ segment.text }}</p>
      </template>
    </div>
    <p v-if="email.attachmentNames.length" class="email-attachments">
      <AppIcon name="document" :size="14" />
      <span>附件：{{ email.attachmentNames.join('、') }}</span>
    </p>
  </article>
</template>
