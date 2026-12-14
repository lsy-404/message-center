import worker from "./index.js";

// Only the active conversation receives group history and scoped change signals.
// Devices may also send small JSON API calls as {"t":"req"} frames, answered with {"t":"res"} frames.
// Devices ping every 60 seconds, under the edge's 100-second idle limit.
const SIGNAL_LIVE_MS = 150_000;
const OWNER_TAG = "owner";
const MAX_FRAME_BYTES = 1024 * 1024;
const TEXT_ENCODER = new TextEncoder();
const VIEW_MS = 7 * 60_000;
const VIEW_INPUT_MAX = 64 * 1024;
const boundedId = (value) => typeof value === "string" && value.length > 0 && value.length <= 500;

async function readViewInput(request) {
  if (!request.body) return null;
  const reader = request.body.getReader();
  const chunks = []; let size = 0;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > VIEW_INPUT_MAX) { await reader.cancel(); return null; }
      chunks.push(value);
    }
    const bytes = new Uint8Array(size); let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch { return null; }
}


export class CommandSignal {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.spaceRequests = new Map();
    // Keep-alive pings are answered without waking the object.
    state.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
  }

  async fetch(request) {
    if (new URL(request.url).pathname === "/live") return Response.json({ connectors: [...this.live()] });
    const pathname = new URL(request.url).pathname;
    if (pathname === "/group-space" && request.method === "POST") return this.groupSpace(request);
    if (pathname === "/view" && request.method === "POST") return this.view(request);
    if (pathname === "/groups" && request.method === "POST") return this.groupsChanged(request);
    const owner = pathname === "/owner";
    const tag = owner ? OWNER_TAG : request.headers.get("x-connector-id") || "";
    if (request.method === "POST") {
      for (const socket of this.state.getWebSockets(tag)) {
        try {
          const event = pathname === "/abort" ? `abort:${request.headers.get("x-operation-id") || ""}`
            : pathname === "/outbound" ? "outbound" : "command";
          socket.send(owner ? "changed" : event);
        } catch {
          // A socket closing at this moment reconnects and polls on its own.
        }
      }
      return new Response(null, { status: 204 });
    }
    if ((request.headers.get("upgrade") || "").toLowerCase() !== "websocket") {
      return new Response("websocket_required", { status: 426 });
    }
    if (!owner) this.spaceRequests.get(tag)?.finish({ ok: false, error: "group_space_changed" });
    const [client, server] = Object.values(new WebSocketPair());
    this.state.acceptWebSocket(server, [tag]);
    const attachment = { acceptedAt: Date.now(), origin: new URL(request.url).origin };
    if (owner) { attachment.viewer = crypto.randomUUID(); attachment.seq = 0; }
    server.serializeAttachment(attachment);
    if (owner) server.send(JSON.stringify({ t: "viewer", id: attachment.viewer }));
    return new Response(null, { status: 101, webSocket: client });
  }

  ownerViews(exclude = null) {
    const now = Date.now();
    return this.state.getWebSockets(OWNER_TAG).flatMap((socket) => {
      if (socket === exclude || socket.readyState !== 1) return [];
      const attachment = socket.deserializeAttachment() || {};
      return attachment.view && attachment.view.until > now ? [{ socket, attachment, view: attachment.view }] : [];
    });
  }

  sendViews(connectorId, { pull, older, exclude, target } = {}) {
    if (!boundedId(connectorId) || connectorId === OWNER_TAG) return false;
    const groups = Object.create(null);
    for (const { view } of this.ownerViews(exclude)) {
      if (view.connectorId === connectorId) groups[view.externalId] = Math.max(groups[view.externalId] || 0, view.until);
    }
    let sent = false;
    for (const socket of this.state.getWebSockets(connectorId)) {
      if (socket === exclude || (target && socket !== target) || socket.readyState !== 1
        || !socket.deserializeAttachment()?.viewsReady) continue;
      try {
        const ids = Object.keys(groups);
        if (target && ids.length) {
          for (const id of ids) socket.send(JSON.stringify({ t: "views", groups, pull: id }));
        } else if (!target) socket.send(JSON.stringify({ t: "views", groups, ...(pull && groups[pull] ? { pull, older } : {}) }));
        sent = true;
      } catch { /* The connector will receive views on reconnect. */ }
    }
    return sent;
  }

  async view(request) {
    const input = await readViewInput(request);
    if (!input || typeof input.header !== "string" || input.header.length > 100 ||
      !boundedId(input.connectorId) || input.connectorId === OWNER_TAG || !boundedId(input.conversationId) || !boundedId(input.externalId)) {
      return Response.json({ status: "offline" });
    }
    const match = /^([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}):([1-9][0-9]*):(open|older|renew)$/i.exec(input.header);
    const seq = match ? Number(match[2]) : 0;
    if (!match || !Number.isSafeInteger(seq)) return Response.json({ status: "offline" });
    const socket = this.state.getWebSockets(OWNER_TAG).find((item) => item.readyState === 1 && item.deserializeAttachment()?.viewer === match[1]);
    if (!socket) return Response.json({ status: "offline" });
    const attachment = socket.deserializeAttachment() || {};
    if (seq <= (attachment.seq || 0)) return Response.json({ status: "offline" });
    const previous = attachment.view;
    const same = previous && previous.until > Date.now() && previous.connectorId === input.connectorId && previous.conversationId === input.conversationId && previous.externalId === input.externalId;
    const view = { connectorId: input.connectorId, conversationId: input.conversationId, externalId: input.externalId, until: Date.now() + VIEW_MS };
    socket.serializeAttachment({ ...attachment, seq, view });
    if (previous && previous.connectorId !== view.connectorId) this.sendViews(previous.connectorId);
    const pull = match[3] !== "renew" || !same ? view.externalId : null;
    const sent = this.sendViews(view.connectorId, { pull, older: match[3] === "older" });
    return Response.json({ status: !sent ? "offline" : pull ? "loading" : "active" });
  }

  history(socket, frame, tags) {
    if (!boundedId(frame.id) || !["ready", "more", "error", "loading"].includes(frame.phase)) return;
    const connectors = tags.filter((tag) => tag !== OWNER_TAG);
    if (connectors.length !== 1) return;
    for (const owner of this.ownerViews()) {
      if (owner.view.connectorId !== connectors[0] || owner.view.externalId !== frame.id) continue;
      try {
        owner.socket.send(JSON.stringify({ t: "history", id: owner.view.conversationId, phase: frame.phase }));
        if (frame.changed === true) owner.socket.send("group-changed");
      } catch { /* Owner disconnected. */ }
    }
  }

  async groupsChanged(request) {
    const input = await readViewInput(request);
    if (!input || !boundedId(input.connectorId) || input.connectorId === OWNER_TAG || !Array.isArray(input.externalIds) ||
      input.externalIds.length > 100 || !input.externalIds.every(boundedId)) return new Response(null, { status: 400 });
    const ids = new Set(input.externalIds);
    for (const owner of this.ownerViews()) {
      if (owner.view.connectorId !== input.connectorId || !ids.has(owner.view.externalId)) continue;
      try { owner.socket.send("group-changed"); } catch { /* Owner disconnected. */ }
    }
    return new Response(null, { status: 204 });
  }

  closeViews(socket) {
    const tags = this.state.getTags(socket);
    if (tags.includes(OWNER_TAG)) {
      const view = socket.deserializeAttachment()?.view;
      if (view) this.sendViews(view.connectorId, { exclude: socket });
      return;
    }
    for (const connectorId of tags) {
      if (this.state.getWebSockets(connectorId).some((other) => other !== socket && other.readyState === 1)) continue;
      for (const owner of this.ownerViews()) {
        if (owner.view.connectorId !== connectorId) continue;
        try { owner.socket.send(JSON.stringify({ t: "history", id: owner.view.conversationId, phase: "offline" })); } catch { /* Owner disconnected. */ }
      }
    }
  }

  async groupSpace(request) {
    const connectorId = request.headers.get("x-connector-id") || "";
    if (!connectorId || connectorId === OWNER_TAG) return Response.json({ ok: false, error: "group_space_unavailable" });
    if (this.spaceRequests.has(connectorId)) return Response.json({ ok: false, error: "group_space_busy" });
    const sockets = this.state.getWebSockets(connectorId).filter((socket) => {
      const pinged = this.state.getWebSocketAutoResponseTimestamp(socket)?.getTime() || 0;
      const attachment = socket.deserializeAttachment() || {};
      return socket.readyState === 1 && Date.now() - Math.max(pinged, attachment.acceptedAt || 0, attachment.lastMessageAt || 0) <= SIGNAL_LIVE_MS;
    });
    if (!sockets.length) return Response.json({ ok: false, error: "group_space_offline" });
    if (sockets.length !== 1) return Response.json({ ok: false, error: "group_space_unavailable" });
    let input;
    try { input = await request.json(); } catch { return Response.json({ ok: false, error: "group_space_unavailable" }); }
    if (this.spaceRequests.has(connectorId)) return Response.json({ ok: false, error: "group_space_busy" });
    const socket = sockets[0];
    if (socket.readyState !== 1 || this.state.getWebSockets(connectorId).filter((item) => item.readyState === 1).length !== 1) {
      return Response.json({ ok: false, error: "group_space_changed" });
    }
    const id = crypto.randomUUID();
    return new Promise((resolve) => {
      const finish = (result) => {
        clearTimeout(timer);
        this.spaceRequests.delete(connectorId);
        resolve(Response.json(result, { headers: { "Cache-Control": "private, no-store" } }));
      };
      const timer = setTimeout(() => finish({ ok: false, error: "group_space_timeout" }), 70_000);
      this.spaceRequests.set(connectorId, { id, socket, finish });
      try { socket.send(JSON.stringify({ t: "space", id, ...input })); }
      catch { finish({ ok: false, error: "group_space_offline" }); }
    });
  }

  // Connectors whose socket was opened or answered a ping within SIGNAL_LIVE_MS.
  live() {
    const connectors = new Set();
    for (const socket of this.state.getWebSockets()) {
      const pinged = this.state.getWebSocketAutoResponseTimestamp(socket)?.getTime() || 0;
      const attachment = socket.deserializeAttachment();
      const active = Math.max(pinged, attachment?.acceptedAt || 0, attachment?.lastMessageAt || 0);
      if (Date.now() - active <= SIGNAL_LIVE_MS) {
        for (const tag of this.state.getTags(socket)) if (tag !== OWNER_TAG) connectors.add(tag);
      }
    }
    return connectors;
  }

  async webSocketMessage(socket, message) {
    if (typeof message !== "string") return;
    const oversize = TEXT_ENCODER.encode(message).length > MAX_FRAME_BYTES;
    let frame;
    if (oversize) {
      frame = { id: Number(/"id"\s*:\s*(\d+)/.exec(message.slice(0, 256))?.[1]) };
    } else {
      try {
        frame = JSON.parse(message);
      } catch {
        return;
      }
    }
    const tags = this.state.getTags(socket);
    if (tags.includes(OWNER_TAG)) {
      if (!oversize && frame?.t === "leave" && Number.isSafeInteger(frame.seq) && frame.seq > 0) {
        const attachment = socket.deserializeAttachment() || {};
        if (frame.seq > (attachment.seq || 0)) {
          const previous = attachment.view;
          socket.serializeAttachment({ ...attachment, seq: frame.seq, view: null });
          if (previous) this.sendViews(previous.connectorId);
        }
      }
      return;
    }
    if (!oversize && frame?.t === "views-ready" && tags.length === 1) {
      const state = socket.deserializeAttachment() || {};
      if (state.viewsReady) return;
      socket.serializeAttachment({ ...state, viewsReady: true });
      this.sendViews(tags[0], { target: socket });
      return;
    }
    if (!oversize && frame?.t === "history") { this.history(socket, frame, tags); return; }
    if (frame?.t === "space-result" && !oversize) {
      for (const pending of this.spaceRequests.values()) {
        if (pending.socket === socket && pending.id === frame.id) {
          pending.finish(frame.result && typeof frame.result === "object" && !Array.isArray(frame.result)
            ? frame.result : { ok: false, error: "group_space_unavailable" });
          break;
        }
      }
      return;
    }
    if (frame?.t !== "req" && !oversize) return;
    const id = frame?.id;
    if (!Number.isSafeInteger(id)) return;
    const attachment = socket.deserializeAttachment() || {};
    socket.serializeAttachment({ ...attachment, lastMessageAt: Date.now() });
    const reply = (status, body) => {
      try {
        socket.send(JSON.stringify({ t: "res", id, status, body }));
      } catch {
        // The socket closed; the client's call times out and its caller retries.
      }
    };
    if (oversize) return reply(413, JSON.stringify({ ok: false, error: "frame_too_large" }));
    const path = typeof frame.path === "string" ? frame.path : "";
    const method = typeof frame.method === "string" ? frame.method.toUpperCase() : "";
    if (!["GET", "POST", "PUT"].includes(method) || !frame.headers || typeof frame.headers !== "object"
      || Array.isArray(frame.headers)) {
      return reply(400, JSON.stringify({ ok: false, error: "bad_request" }));
    }
    const route = path.split("?")[0];
    if (!route.startsWith("/api/connectors/") || route === "/api/connectors/signal"
      || route.startsWith("/api/connectors/files/")) {
      return reply(404, JSON.stringify({ ok: false, error: "not_dispatchable" }));
    }
    try {
      const init = { method, headers: frame.headers };
      if (method !== "GET" && typeof frame.body === "string") {
        init.body = frame.bodyEncoding === "base64"
          ? Uint8Array.from(atob(frame.body), (char) => char.charCodeAt(0))
          : frame.body;
      }
      const response = await worker.fetch(
        new Request(`${attachment.origin || "https://message-center.internal"}${path}`, init),
        this.dispatchEnv(),
        { waitUntil: (promise) => this.state.waitUntil(promise), passThroughOnException() {} },
      );
      reply(response.status, await response.text());
    } catch (error) {
      console.error(JSON.stringify({ event: "signal_dispatch_failed", path: route,
        message: error instanceof Error ? error.message : String(error) }));
      reply(500, JSON.stringify({ ok: false, error: "dispatch_failed" }));
    }
  }

  // A dispatched route signals through this object directly: an object cannot fetch its own stub.
  dispatchEnv() {
    const self = { fetch: (input, init) => this.fetch(new Request(input, init)) };
    return { ...this.env, COMMAND_SIGNAL: { idFromName: () => "self", get: () => self } };
  }

  webSocketClose(socket, code) {
    this.closeViews(socket);
    this.closeSpace(socket);
    try {
      socket.close(code === 1005 || code === 1006 ? 1000 : code, "closed");
    } catch {
      // Already closed by the runtime's automatic close reply.
    }
  }

  webSocketError(socket) { this.closeViews(socket); this.closeSpace(socket); }

  closeSpace(socket) {
    for (const pending of this.spaceRequests.values()) {
      if (pending.socket === socket) pending.finish({ ok: false, error: "group_space_offline" });
    }
  }
}

export async function requestGroupSpace(env, connectorId, input) {
  if (!env.COMMAND_SIGNAL) return { ok: false, error: "group_space_unavailable" };
  try {
    const response = await signalStub(env).fetch("https://command-signal/group-space", {
      method: "POST", headers: { "x-connector-id": connectorId, "content-type": "application/json" },
      body: JSON.stringify(input),
    });
    return await response.json();
  } catch {
    return { ok: false, error: "group_space_unavailable" };
  }
}

function signalStub(env) {
  return env.COMMAND_SIGNAL.get(env.COMMAND_SIGNAL.idFromName("commands"));
}

export function openCommandSignal(request, env, connectorId) {
  const headers = new Headers(request.headers);
  headers.set("x-connector-id", connectorId);
  return signalStub(env).fetch(new Request(request.url, { method: "GET", headers }));
}

export async function signalCommand(env, connectorId, outbound = false) {
  if (!env.COMMAND_SIGNAL) return;
  try {
    await signalStub(env).fetch(outbound ? "https://command-signal/outbound" : "https://command-signal/notify", {
      method: "POST", headers: { "x-connector-id": connectorId },
    });
  } catch (error) {
    console.error(JSON.stringify({ event: "command_signal_failed",
      message: error instanceof Error ? error.message : String(error) }));
  }
}

export async function signalAbort(env, connectorId, operationId) {
  if (!env.COMMAND_SIGNAL) return;
  await signalStub(env).fetch("https://command-signal/abort", {
    method: "POST", headers: { "x-connector-id": connectorId, "x-operation-id": operationId },
  });
}

const LIVE_CACHE_MS = 20_000;
let liveCache = null;
// Status views share one answer per isolate for a few seconds; the abort path asks for a fresh one.
export async function liveSignals(env, { fresh = false } = {}) {
  if (!env.COMMAND_SIGNAL) return new Set();
  if (!fresh && liveCache && Date.now() - liveCache.at < LIVE_CACHE_MS) return liveCache.value;
  try {
    const response = await signalStub(env).fetch("https://command-signal/live");
    const value = new Set((await response.json()).connectors || []);
    liveCache = { at: Date.now(), value };
    return value;
  } catch (error) {
    console.error(JSON.stringify({ event: "command_signal_live_failed",
      message: error instanceof Error ? error.message : String(error) }));
    return new Set();
  }
}

export function openOwnerSignal(request, env) {
  return signalStub(env).fetch(new Request("https://command-signal/owner", { method: "GET", headers: request.headers }));
}

export async function signalOwner(env) {
  if (!env.COMMAND_SIGNAL) return;
  try {
    await signalStub(env).fetch("https://command-signal/owner", { method: "POST" });
  } catch (error) {
    console.error(JSON.stringify({ event: "owner_signal_failed",
      message: error instanceof Error ? error.message : String(error) }));
  }
}

export async function viewGroup(env, header, connectorId, conversationId, externalId) {
  if (!env.COMMAND_SIGNAL) return "offline";
  try {
    const response = await signalStub(env).fetch("https://command-signal/view", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ header, connectorId, conversationId, externalId }) });
    const value = await response.json();
    return ["loading", "offline", "active"].includes(value.status) ? value.status : "offline";
  } catch { return "offline"; }
}

export async function signalGroups(env, connectorId, externalIds) {
  if (!env.COMMAND_SIGNAL || !Array.isArray(externalIds) || !externalIds.length) return;
  for (let i = 0; i < externalIds.length; i += 100) {
    try {
      await signalStub(env).fetch("https://command-signal/groups", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ connectorId, externalIds: externalIds.slice(i, i + 100) }) });
    } catch { return; }
  }
}
