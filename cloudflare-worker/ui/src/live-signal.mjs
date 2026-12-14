const PING_MS = 60_000
const DEAD_MS = 150_000
const VIEWER_ID = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i
const HISTORY_PHASES = new Set(['ready', 'more', 'loading', 'error', 'offline'])
const groupListeners = new Set()
let viewer = null
let groupSeq = 0
let groupListening = false

function sendGroupEvent(event) {
  for (const listener of groupListeners) listener(event)
}

export function subscribeGroupView(listener) {
  groupListeners.add(listener)
  listener({ t: 'viewer', id: viewer?.id ?? null })
  return () => { groupListeners.delete(listener) }
}

export function groupViewHeader(action) {
  if (!viewer || viewer.socket.readyState !== WebSocket.OPEN) return undefined
  groupListening = true
  return `${viewer.id}:${++groupSeq}:${action}`
}

export function leaveGroupView() {
  if (!groupListening) return
  groupListening = false
  if (viewer?.socket.readyState === WebSocket.OPEN) {
    try { viewer.socket.send(JSON.stringify({ t: 'leave', seq: ++groupSeq })) } catch { /* The socket is closing. */ }
  }
}

function liveUrl() {
  const url = new URL('/messages/api/live', location.origin)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.href
}

export function createLiveSignal(onChanged, url = liveUrl(), onDisconnect, onGroupChanged) {
  let socket
  let pingTimer
  let retryTimer
  let lastHeard = 0
  let backoff = 1_000
  let running = false

  const cleanup = () => {
    if (pingTimer !== undefined) window.clearInterval(pingTimer)
    pingTimer = undefined
    if (socket) {
      socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null
      if (viewer?.socket === socket) {
        leaveGroupView()
        viewer = null
        sendGroupEvent({ t: 'viewer', id: null })
      }
      try { socket.close() } catch { /* already closed */ }
    }
    socket = undefined
  }

  const retry = () => {
    cleanup()
    if (!running) return
    onDisconnect?.()
    retryTimer = window.setTimeout(connect, backoff)
    backoff = Math.min(backoff * 2, 60_000)
  }

  const connect = () => {
    retryTimer = undefined
    if (!running) return
    socket = new WebSocket(url)
    socket.onopen = () => {
      backoff = 1_000
      lastHeard = Date.now()
      onChanged()
      pingTimer = window.setInterval(() => {
        if (Date.now() - lastHeard > DEAD_MS) return retry()
        socket?.send('ping')
      }, PING_MS)
    }
    socket.onmessage = (event) => {
      lastHeard = Date.now()
      if (event.data === 'changed') return onChanged()
      if (event.data === 'group-changed') return onGroupChanged?.()
      if (typeof event.data !== 'string' || !event.data.startsWith('{')) return
      let frame
      try { frame = JSON.parse(event.data) } catch { return }
      if (frame?.t === 'viewer' && typeof frame.id === 'string' && VIEWER_ID.test(frame.id)) {
        if (viewer?.id === frame.id && viewer.socket === socket) return
        viewer = { id: frame.id, socket }
        sendGroupEvent({ t: 'viewer', id: frame.id })
      } else if (viewer?.socket === socket && frame?.t === 'history' && typeof frame.id === 'string' && HISTORY_PHASES.has(frame.phase)) {
        sendGroupEvent({ t: 'history', id: frame.id, phase: frame.phase })
      }
    }
    socket.onclose = retry
    socket.onerror = retry
  }

  return {
    start() {
      if (running) return
      running = true
      connect()
    },
    connected() {
      return socket?.readyState === WebSocket.OPEN
    },
    stop() {
      running = false
      if (retryTimer !== undefined) window.clearTimeout(retryTimer)
      retryTimer = undefined
      cleanup()
    },
  }
}
