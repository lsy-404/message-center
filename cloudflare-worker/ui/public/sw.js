const staticCache = 'message-center-static-v1'
const scope = new URL(self.registration.scope)

self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

self.addEventListener('fetch', (event) => {
  const { request } = event
  const url = new URL(request.url)
  if (request.method !== 'GET' || url.origin !== scope.origin || url.search
    || !url.pathname.startsWith(scope.pathname)
    || !/^assets\/[\w.-]+-[\w-]{8}\.(js|css)$/.test(url.pathname.slice(scope.pathname.length))
    || !['script', 'style'].includes(request.destination)) return
  event.respondWith(readStaticAsset(event))
})

async function readStaticAsset(event) {
  const { request } = event
  const cache = await caches.open(staticCache).catch(() => null)
  const cached = await cache?.match(request).catch(() => null)
  if (cached) return cached
  const response = await fetch(request)
  if (cache && response.status === 200 && !response.redirected
    && /(?:^|,\s*)immutable(?:,|$)/i.test(response.headers.get('cache-control') || '')) {
    event.waitUntil((async () => {
      await cache.put(request, response.clone())
      const keys = await cache.keys()
      await Promise.all(keys.slice(0, Math.max(keys.length - 64, 0)).map((key) => cache.delete(key)))
    })().catch(() => {}))
  }
  return response
}

self.addEventListener('push', (event) => {
  let data = {}
  try { data = event.data ? event.data.json() : {} } catch { data = {} }
  event.waitUntil(self.registration.showNotification(data.title || 'Message Center', {
    body: data.body || '',
    tag: data.tag || undefined,
    renotify: Boolean(data.tag) && !data.mailMessageId,
    icon: 'icon-192.png',
    badge: 'icon-192.png',
    data: { conversationId: data.conversationId || null, mailMessageId: data.mailMessageId || null },
  }))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const { conversationId, mailMessageId } = event.notification.data || {}
  if (mailMessageId) {
    event.waitUntil(openMail(mailMessageId))
    return
  }
  const query = conversationId ? `?conversation=${encodeURIComponent(conversationId)}` : ''
  const panel = new URL(`index.html${query}`, self.registration.scope).href
  const shell = new URL(`app${query}`, self.registration.scope).href
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    const frame = windows.find((client) => client.frameType === 'nested' && new URL(client.url).pathname === new URL(self.registration.scope).pathname + 'index.html')
    if (frame) {
      const ready = !conversationId || await fetch(panel, { redirect: 'manual', cache: 'no-store' }).then((response) => response.ok, () => false)
      if (!ready) {
        await self.clients.openWindow(shell)
        return
      }
      const tops = windows.filter((client) => client.frameType === 'top-level')
      await (tops.length === 1 ? tops[0] : frame).focus()
      if (conversationId && !await openInClient(frame, { conversation: conversationId }) && 'navigate' in frame) await frame.navigate(panel)
      return
    }
    const open = windows.find((client) => client.frameType !== 'nested'
      && client.url.startsWith(self.registration.scope) && new URL(client.url).pathname !== new URL('mail', scope).pathname)
    if (open) {
      await open.focus()
      if (conversationId && !await openInClient(open, { conversation: conversationId }) && 'navigate' in open) await open.navigate(shell)
      return
    }
    await self.clients.openWindow(shell)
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
      client.postMessage({ type: 'notification-open', ...target }, [channel.port2])
    } catch {
      finish(false)
    }
  })
}

async function openMail(id) {
  const target = new URL('mail', scope)
  target.searchParams.set('mailMessage', id)
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
  const mail = windows.find((client) => client.frameType !== 'nested' && new URL(client.url).pathname === target.pathname)
  if (mail && await openInClient(mail, { mailMessage: id })) {
    await mail.focus()
    return
  }
  if (mail && 'navigate' in mail) {
    const navigated = await mail.navigate(target.href).catch(() => null)
    if (navigated) {
      await navigated.focus()
      return
    }
  }
  await self.clients.openWindow(target.href)
}
