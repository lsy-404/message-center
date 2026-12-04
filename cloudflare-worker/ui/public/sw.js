self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

self.addEventListener('push', (event) => {
  let data = {}
  try { data = event.data ? event.data.json() : {} } catch { data = {} }
  event.waitUntil(self.registration.showNotification(data.title || 'Message Center', {
    body: data.body || '',
    tag: data.tag || undefined,
    renotify: Boolean(data.tag),
    icon: 'icon-192.png',
    badge: 'icon-192.png',
    data: { conversationId: data.conversationId || null },
  }))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const conversationId = event.notification.data && event.notification.data.conversationId
  const query = conversationId ? `?conversation=${encodeURIComponent(conversationId)}` : ''
  const panel = new URL(`index.html${query}`, self.registration.scope).href
  const shell = new URL(`app${query}`, self.registration.scope).href
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    const frame = windows.find((client) => client.frameType === 'nested' && new URL(client.url).pathname === new URL(self.registration.scope).pathname + 'index.html')
    if (frame) {
      const top = windows.find((client) => client.frameType === 'top-level' && new URL(client.url).origin === self.location.origin)
      if (top) await top.focus()
      if (conversationId && 'navigate' in frame) await frame.navigate(panel)
      return
    }
    const open = windows.find((client) => client.frameType !== 'nested' && client.url.startsWith(self.registration.scope))
    if (open) {
      await open.focus()
      if (conversationId && 'navigate' in open) await open.navigate(shell)
      return
    }
    await self.clients.openWindow(shell)
  })())
})
