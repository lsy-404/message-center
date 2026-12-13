const GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me";
const GOOGLE_TOKEN = "https://oauth2.googleapis.com/token";
const GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth";
const MAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.send"];
const PAGE_SIZE = 50;
const INITIAL_SYNC_SECONDS = 30 * 24 * 60 * 60;
const REQUEST_TIMEOUT_MS = 10_000;
const MAX_RAW_BYTES = 25 * 1024 * 1024;
const MAX_RAW_BASE64_BYTES = Math.ceil(MAX_RAW_BYTES / 3) * 4;
const MAX_RAW_RESPONSE_BYTES = MAX_RAW_BASE64_BYTES + 1024;
const encoder = new TextEncoder();
const decoder = new TextDecoder();

class GmailMailError extends Error {
  constructor(code, status = 503) {
    super(code);
    this.name = "GmailMailError";
    this.code = code;
    this.status = status;
  }
}

function required(value) {
  if (typeof value !== "string" || !value) throw new GmailMailError("gmail_invalid_request", 400);
  return value;
}

function base64UrlEncode(bytes) {
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x8000) binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
  return btoa(binary).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

function base64UrlDecode(input) {
  // Gmail pads `raw` with "=" even though it is base64url.
  const value = typeof input === "string" ? input.replace(/=+$/, "") : input;
  if (typeof value !== "string" || !/^[A-Za-z0-9_-]*$/.test(value)) throw new GmailMailError("gmail_invalid_response");
  const padded = value.replaceAll("-", "+").replaceAll("_", "/") + "=".repeat((4 - value.length % 4) % 4);
  try {
    const binary = atob(padded);
    return Uint8Array.from(binary, (character) => character.charCodeAt(0));
  } catch {
    throw new GmailMailError("gmail_invalid_response");
  }
}

function encodeCursor(value) {
  return `g1.${base64UrlEncode(encoder.encode(JSON.stringify(value)))}`;
}

function decodeCursor(cursor) {
  if (typeof cursor !== "string" || !cursor) return null;
  if (!cursor.startsWith("g1.")) return { mode: "history", snapshot: cursor };
  try {
    const value = JSON.parse(decoder.decode(base64UrlDecode(cursor.slice(3))));
    if (!value || typeof value !== "object" || !["list", "history"].includes(value.mode) ||
        typeof value.snapshot !== "string" || !value.snapshot ||
        (value.pageToken !== undefined && (typeof value.pageToken !== "string" || !value.pageToken)) ||
        (value.offset !== undefined && (!Number.isSafeInteger(value.offset) || value.offset < 0))) throw new Error("invalid cursor");
    return value;
  } catch {
    throw new GmailMailError("gmail_invalid_cursor", 400);
  }
}

async function providerFetch(url, options = {}) {
  try {
    return await fetch(url, { ...options, redirect: "manual", signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
  } catch {
    throw new GmailMailError("gmail_unavailable");
  }
}

async function jsonRequest(url, options = {}) {
  const response = await providerFetch(url, options);
  if (!response.ok) {
    if (url === GOOGLE_TOKEN && response.status === 400) {
      const body = await response.json().catch(() => null);
      if (body?.error === "invalid_grant") throw new GmailMailError("mail_oauth_invalid_grant", 400);
    }
    const status = response.status === 401 || response.status === 403 ? response.status : response.status >= 500 ? 503 : response.status;
    throw new GmailMailError(status === 401 || status === 403 ? "gmail_unauthorized" : status === 503 ? "gmail_unavailable" : "gmail_request_failed", status);
  }
  try {
    return await response.json();
  } catch {
    throw new GmailMailError("gmail_invalid_response");
  }
}

function gmailRequest(path, accessToken, options) {
  return jsonRequest(`${GMAIL_API}${path}`, {
    ...options,
    headers: { authorization: `Bearer ${required(accessToken)}`, ...(options?.headers || {}) },
  });
}

function tokenRequest(params) {
  return jsonRequest(GOOGLE_TOKEN, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams(params),
  });
}

function tokenResult(result, includeRefresh) {
  if (typeof result.access_token !== "string" || !result.access_token || !Number.isFinite(result.expires_in) || result.expires_in <= 0) {
    throw new GmailMailError("gmail_invalid_response");
  }
  if (typeof result.scope === "string" && MAIL_SCOPES.some((scope) => !result.scope.split(/\s+/).includes(scope))) {
    throw new GmailMailError("mail_permissions_missing", 403);
  }
  const tokens = { accessToken: result.access_token, expiresIn: result.expires_in };
  if (includeRefresh && typeof result.refresh_token === "string" && result.refresh_token) tokens.refreshToken = result.refresh_token;
  return tokens;
}

function listedItems(messages) {
  if (!Array.isArray(messages)) return [];
  return messages.flatMap((message) => typeof message?.id === "string" && message.id ? [{
    id: message.id,
    ...(typeof message.threadId === "string" && message.threadId ? { threadId: message.threadId } : {}),
  }] : []);
}

function historyItems(history) {
  const messages = new Map();
  for (const entry of Array.isArray(history) ? history : []) {
    for (const change of [...(Array.isArray(entry?.messagesAdded) ? entry.messagesAdded : []), ...(Array.isArray(entry?.labelsAdded) ? entry.labelsAdded : [])]) {
      const message = change?.message;
      if (typeof message?.id === "string" && message.id) messages.set(message.id, message);
    }
  }
  return listedItems([...messages.values()]);
}

async function mailboxProfile(accessToken) {
  const profile = await gmailRequest("/profile", accessToken);
  if (typeof profile.emailAddress !== "string" || !profile.emailAddress || typeof profile.historyId !== "string" || !profile.historyId) {
    throw new GmailMailError("gmail_invalid_response");
  }
  return profile;
}

async function limitedResponseBody(response) {
  const length = Number(response.headers.get("content-length"));
  if (Number.isFinite(length) && length > MAX_RAW_RESPONSE_BYTES) throw new GmailMailError("mail_message_too_large", 413);
  if (!response.body) throw new GmailMailError("gmail_invalid_response");
  const reader = response.body.getReader();
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > MAX_RAW_RESPONSE_BYTES) {
        await reader.cancel();
        throw new GmailMailError("mail_message_too_large", 413);
      }
      chunks.push(value);
    }
  } catch (error) {
    if (error instanceof GmailMailError) throw error;
    throw new GmailMailError("gmail_invalid_response");
  }
  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

export const gmailMail = {
  authorizationUrl({ clientId, redirectUri, state, challenge }) {
    const url = new URL(GOOGLE_AUTHORIZE);
    url.search = new URLSearchParams({
      client_id: required(clientId), redirect_uri: required(redirectUri), response_type: "code", scope: MAIL_SCOPES.join(" "),
      state: required(state), code_challenge: required(challenge), code_challenge_method: "S256", access_type: "offline",
      prompt: "consent", include_granted_scopes: "true",
    }).toString();
    return url.href;
  },

  async exchangeCode({ clientId, clientSecret, redirectUri, code, verifier }) {
    return tokenResult(await tokenRequest({
      client_id: required(clientId), client_secret: required(clientSecret), redirect_uri: required(redirectUri),
      code: required(code), code_verifier: required(verifier), grant_type: "authorization_code",
    }), true);
  },

  async refreshToken({ clientId, clientSecret, refreshToken }) {
    return tokenResult(await tokenRequest({
      client_id: required(clientId), client_secret: required(clientSecret), refresh_token: required(refreshToken), grant_type: "refresh_token",
    }), true);
  },

  async getIdentity(accessToken) {
    const [profile, sendAs] = await Promise.all([mailboxProfile(accessToken), gmailRequest("/settings/sendAs", accessToken)]);
    const aliases = [...new Set((Array.isArray(sendAs.sendAs) ? sendAs.sendAs : [])
      .filter((entry) => entry?.verificationStatus === "accepted").map((entry) => entry.sendAsEmail)
      .filter((address) => typeof address === "string" && address && address !== profile.emailAddress))];
    return { id: profile.emailAddress, address: profile.emailAddress, aliases, sendAliases: aliases };
  },

  async syncInbox(accessToken, cursor) {
    const parsed = decodeCursor(cursor);
    if (!parsed || parsed.mode === "list") {
      const snapshot = parsed?.snapshot || (await mailboxProfile(accessToken)).historyId;
      const since = parsed?.since || Math.floor(Date.now() / 1000) - INITIAL_SYNC_SECONDS;
      const query = new URLSearchParams({ maxResults: String(PAGE_SIZE), labelIds: "INBOX", q: "after:" + since });
      if (parsed?.pageToken) query.set("pageToken", parsed.pageToken);
      const page = await gmailRequest(`/messages?${query}`, accessToken);
      const hasMore = typeof page.nextPageToken === "string" && page.nextPageToken;
      return {
        items: listedItems(page.messages).map((item) => ({ ...item, notifyPush: false })),
        cursor: hasMore ? encodeCursor({ mode: "list", snapshot, since, pageToken: page.nextPageToken }) : encodeCursor({ mode: "history", snapshot }),
        more: Boolean(hasMore),
      };
    }

    const query = new URLSearchParams({ startHistoryId: parsed.snapshot, maxResults: String(PAGE_SIZE), labelId: "INBOX" });
    if (parsed.pageToken) query.set("pageToken", parsed.pageToken);
    let page;
    try {
      page = await gmailRequest(`/history?${query}`, accessToken);
    } catch (error) {
      if (error.status === 404) return gmailMail.syncInbox(accessToken, null);
      throw error;
    }
    if (typeof page.historyId !== "string" || !page.historyId) throw new GmailMailError("gmail_invalid_response");
    const items = historyItems(page.history);
    const offset = parsed.offset || 0;
    const pageItems = items.slice(offset, offset + PAGE_SIZE);
    const moreItems = offset + pageItems.length < items.length;
    const hasMorePages = typeof page.nextPageToken === "string" && page.nextPageToken;
    const nextCursor = moreItems
      ? encodeCursor({ mode: "history", snapshot: parsed.snapshot, ...(parsed.pageToken ? { pageToken: parsed.pageToken } : {}), offset: offset + pageItems.length })
      : hasMorePages
        ? encodeCursor({ mode: "history", snapshot: parsed.snapshot, pageToken: page.nextPageToken })
        : encodeCursor({ mode: "history", snapshot: page.historyId });
    return { items: pageItems.map((item) => ({ ...item, notifyPush: true })), cursor: nextCursor, more: Boolean(moreItems || hasMorePages) };
  },

  /** New inbox mail announced on the Pub/Sub topic `topicName`; Gmail keeps a watch about seven days. */
  async subscribe(accessToken, { topicName }) {
    const result = await gmailRequest("/watch", accessToken, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ topicName: required(topicName), labelIds: ["INBOX"], labelFilterBehavior: "include" }),
    });
    const expires = Number(result.expiration);
    if (!Number.isFinite(expires) || expires <= 0) throw new GmailMailError("gmail_invalid_response");
    return { id: "watch", expiresAt: expires };
  },

  async getRaw(accessToken, id) {
    const response = await providerFetch(`${GMAIL_API}/messages/${encodeURIComponent(required(id))}?format=raw`, {
      headers: { authorization: `Bearer ${required(accessToken)}` },
    });
    if (!response.ok) {
      const status = response.status === 401 || response.status === 403 ? response.status : response.status >= 500 ? 503 : response.status;
      throw new GmailMailError(status === 401 || status === 403 ? "gmail_unauthorized" : status === 503 ? "gmail_unavailable" : "gmail_request_failed", status);
    }
    let message;
    try { message = JSON.parse(decoder.decode(await limitedResponseBody(response))); } catch (error) {
      if (error instanceof GmailMailError) throw error;
      throw new GmailMailError("gmail_invalid_response");
    }
    if (typeof message.raw !== "string" || message.raw.length > MAX_RAW_BASE64_BYTES) throw new GmailMailError("mail_message_too_large", 413);
    const raw = base64UrlDecode(message.raw);
    if (raw.byteLength > MAX_RAW_BYTES) throw new GmailMailError("mail_message_too_large", 413);
    return raw;
  },

  async sendRaw(accessToken, { raw, threadId, replyId: _replyId, from: _from } = {}) {
    if (!(raw instanceof Uint8Array)) throw new GmailMailError("gmail_invalid_request", 400);
    const body = { raw: base64UrlEncode(raw) };
    if (threadId !== undefined) body.threadId = required(threadId);
    const result = await gmailRequest("/messages/send", accessToken, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    });
    if (result.id !== undefined && (typeof result.id !== "string" || !result.id)) throw new GmailMailError("gmail_invalid_response");
    return typeof result.id === "string" ? { id: result.id } : {};
  },
};
