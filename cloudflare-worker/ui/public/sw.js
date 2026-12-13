self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => {
  event.waitUntil(Promise.all([self.clients.claim(), caches.delete('message-center-static-v1')]))
})

self.addEventListener('push', (event) => {
  let data = {}
  try { data = event.data ? event.data.json() : {} } catch { data = {} }
  event.waitUntil(self.registration.showNotification(data.title || 'ME', {
    body: data.body || '',
    tag: data.tag || undefined,
    renotify: Boolean(data.tag) && data.view === 'chat',
    icon: '/devices/me-192.png',
    badge: '/devices/me-badge.png',
    data: {
      view: data.view, messageId: data.messageId, conversationId: data.conversationId,
      mailMessageId: data.mailMessageId, connectorId: data.connectorId,
    },
  }))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const data = event.notification.data || {}
  const target = {
    type: 'notification-open',
    view: data.view,
    conversation: data.conversationId,
    messageId: data.messageId,
    mailMessage: data.mailMessageId,
    connectorId: data.connectorId,
  }
  event.waitUntil((async () => {
    const allowed = new Set(['/', '/messages', '/messages/', '/messages/app', '/messages/mail', '/devices/'])
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    for (const client of windows) {
      const url = new URL(client.url)
      if (client.frameType !== 'top-level' || url.origin !== self.location.origin || !allowed.has(url.pathname)) continue
      if (await openInClient(client, target)) {
        await client.focus()
        return
      }
    }
    const message = ['chat', 'mail', 'sms'].includes(data.view)
    const url = new URL(message ? '/messages/' : '/', self.location.origin)
    if (message) url.searchParams.set('view', data.view)
    if (data.view === 'mail' && data.mailMessageId) url.searchParams.set('mailMessage', data.mailMessageId)
    if (data.view === 'sms' && data.connectorId) url.searchParams.set('connectorId', data.connectorId)
    if (data.view !== 'mail' && data.conversationId) url.searchParams.set('conversation', data.conversationId)
    if (data.view !== 'mail' && data.messageId) url.searchParams.set('messageId', data.messageId)
    await self.clients.openWindow(url.href)
  })())
})

function openInClient(client, target) {
  return new Promise((resolve) => {
    const channel = new MessageChannel()
    const finish = (opened) => {
      clearTimeout(timer)
      channel.port1.close()
      resolve(opened)
    }
    const timer = setTimeout(() => finish(false), 600)
    channel.port1.onmessage = ({ data }) => finish(data === 'opened')
    try {
      client.postMessage(target, [channel.port2])
    } catch {
      finish(false)
    }
  })
}
