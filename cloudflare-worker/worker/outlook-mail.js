const AUTHORITY = "https://login.microsoftonline.com/common/oauth2/v2.0";
const GRAPH = "https://graph.microsoft.com/v1.0";
const REQUEST_TIMEOUT_MS = 15_000;
const MAX_RAW_BYTES = 25 * 1024 * 1024;
const MAX_DELTA_PAGES = 2;
const DELTA_PAGE_SIZE = 25;
const INITIAL_SYNC_MS = 30 * 24 * 60 * 60_000;
const encoder = new TextEncoder();

class OutlookMailError extends Error {
  constructor(code, status = 502) {
    super(code);
    this.name = "OutlookMailError";
    this.code = code;
    this.status = status;
  }
}

function input(value, code = "mail_invalid_input") {
  if (typeof value !== "string" || !value || value.length > 8192) throw new OutlookMailError(code, 400);
  return value;
}

function providerError(response, fallback = "mail_provider_error") {
  if (response.status === 400) return new OutlookMailError("mail_provider_rejected", 400);
  if (response.status === 401) return new OutlookMailError("mail_unauthorized", 401);
  if (response.status === 403) return new OutlookMailError("mail_forbidden", 403);
  if (response.status === 404) return new OutlookMailError("mail_not_found", 404);
  if (response.status === 410) return new OutlookMailError("mail_cursor_expired", 410);
  if (response.status === 408 || response.status === 504) return new OutlookMailError("mail_provider_timeout", 504);
  if (response.status === 413) return new OutlookMailError("mail_message_too_large", 413);
  if (response.status === 429) return new OutlookMailError("mail_rate_limited", 429);
  return new OutlookMailError(fallback, response.status >= 500 ? 502 : 502);
}

async function request(url, options = {}, errorCode) {
  try {
    const response = await fetch(url, { ...options, redirect: "manual", signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
    if (errorCode === "mail_token_exchange_failed" && response.status === 400) {
      const body = await response.json().catch(() => null);
      if (body?.error === "invalid_grant") throw new OutlookMailError("mail_oauth_invalid_grant", 400);
    }
    if (!response.ok) throw providerError(response, errorCode);
    return response;
  } catch (error) {
    if (error instanceof OutlookMailError) throw error;
    throw new OutlookMailError("mail_provider_unavailable", 503);
  }
}

function bearer(accessToken) {
  return { authorization: `Bearer ${input(accessToken, "mail_invalid_token")}` };
}

function tokenResult(payload) {
  if (!payload || typeof payload.access_token !== "string" || !payload.access_token) {
    throw new OutlookMailError("mail_token_invalid", 502);
  }
  const expiresIn = Number(payload.expires_in);
  if (typeof payload.scope === "string") {
    const scopes = payload.scope.toLowerCase().split(/\s+/).map((scope) => scope.split("/").at(-1));
    if (!["mail.read", "mail.send"].every((scope) => scopes.includes(scope))) {
      throw new OutlookMailError("mail_permissions_missing", 403);
    }
  }
  return {
    accessToken: payload.access_token,
    ...(typeof payload.refresh_token === "string" && payload.refresh_token ? { refreshToken: payload.refresh_token } : {}),
    expiresIn: Number.isFinite(expiresIn) && expiresIn > 0 ? expiresIn : 3600,
  };
}

async function token(params) {
  const response = await request(`${AUTHORITY}/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams(params),
  }, "mail_token_exchange_failed");
  let payload;
  try { payload = await response.json(); } catch { throw new OutlookMailError("mail_token_invalid", 502); }
  return tokenResult(payload);
}

function graphUrl(path) {
  return new URL(`${GRAPH}${path}`);
}

function safeDeltaUrl(cursor) {
  if (!cursor) {
    const url = graphUrl("/me/mailFolders/inbox/messages/delta");
    url.searchParams.set("$select", "id,conversationId,toRecipients,ccRecipients,bccRecipients");
    url.searchParams.set("$filter", "receivedDateTime ge " + new Date(Date.now() - INITIAL_SYNC_MS).toISOString());
    url.searchParams.set("changeType", "created");
    return url;
  }
  if (typeof cursor !== "string" || cursor.length > 8192) throw new OutlookMailError("mail_invalid_cursor", 400);
  let url;
  try { url = new URL(cursor); } catch { throw new OutlookMailError("mail_invalid_cursor", 400); }
  if (url.protocol !== "https:" || url.hostname !== "graph.microsoft.com" || url.port || url.username || url.password || url.hash ||
      !/^\/v1\.0\/me\/mailFolders(?:\/inbox|\('inbox'\))\/messages\/delta$/i.test(url.pathname)) {
    throw new OutlookMailError("mail_invalid_cursor", 400);
  }
  return url;
}

function recipients(message) {
  const addresses = [];
  for (const field of [message?.toRecipients, message?.ccRecipients, message?.bccRecipients]) {
    if (!Array.isArray(field)) continue;
    for (const recipient of field) {
      const address = recipient?.emailAddress?.address;
      if (typeof address === "string" && address && address.length <= 320) addresses.push(address);
    }
  }
  return [...new Set(addresses)];
}

function bytesToBase64(bytes) {
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 8192) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
  }
  return btoa(binary);
}

export const outlookMail = {
  authorizationUrl({ clientId, redirectUri, state, challenge }) {
    const url = new URL(`${AUTHORITY}/authorize`);
    url.search = new URLSearchParams({
      client_id: input(clientId),
      response_type: "code",
      redirect_uri: input(redirectUri),
      response_mode: "query",
      scope: "offline_access User.Read Mail.Read Mail.Send",
      state: input(state),
      code_challenge: input(challenge),
      code_challenge_method: "S256",
    }).toString();
    return url.href;
  },

  exchangeCode({ clientId, clientSecret, redirectUri, code, verifier }) {
    return token({ client_id: input(clientId), client_secret: input(clientSecret), redirect_uri: input(redirectUri),
      code: input(code), code_verifier: input(verifier), grant_type: "authorization_code" });
  },

  refreshToken({ clientId, clientSecret, refreshToken }) {
    return token({ client_id: input(clientId), client_secret: input(clientSecret), refresh_token: input(refreshToken), grant_type: "refresh_token" });
  },

  async getIdentity(accessToken) {
    const url = graphUrl("/me");
    url.searchParams.set("$select", "id,mail,userPrincipalName,proxyAddresses");
    const response = await request(url, { headers: bearer(accessToken) });
    let user;
    try { user = await response.json(); } catch { throw new OutlookMailError("mail_identity_invalid", 502); }
    const address = typeof user?.mail === "string" && user.mail ? user.mail : user?.userPrincipalName;
    if (typeof user?.id !== "string" || !user.id || typeof address !== "string" || !address) {
      throw new OutlookMailError("mail_identity_invalid", 502);
    }
    const aliases = Array.isArray(user.proxyAddresses) ? user.proxyAddresses
      .filter((item) => typeof item === "string" && /^smtp:/i.test(item))
      .map((item) => item.slice(5)).filter((item) => item && item.toLowerCase() !== address.toLowerCase()) : [];
    // Graph sendMail in MIME form sends from the primary address, so no alias is offered for sending.
    return { id: user.id, address, aliases: [...new Set(aliases.map((item) => item.toLowerCase()))], sendAliases: [] };
  },

  async syncInbox(accessToken, cursor) {
    const initial = !cursor || (typeof cursor === "string" && cursor.startsWith("initial:"));
    let url = safeDeltaUrl(initial && cursor ? cursor.slice(8) : cursor);
    const items = [];
    for (let page = 0; page < MAX_DELTA_PAGES; page += 1) {
      let response;
      try {
        response = await request(url, { headers: { ...bearer(accessToken), Prefer: `IdType=\"ImmutableId\", odata.maxpagesize=${DELTA_PAGE_SIZE}` } });
      } catch (error) {
        if (error.status === 410 && cursor) return outlookMail.syncInbox(accessToken, null);
        throw error;
      }
      let body;
      try { body = await response.json(); } catch { throw new OutlookMailError("mail_sync_invalid", 502); }
      if (!Array.isArray(body?.value)) throw new OutlookMailError("mail_sync_invalid", 502);
      for (const message of body.value) {
        if (message?.["@removed"] || typeof message?.id !== "string" || !message.id) continue;
        items.push({ id: message.id, ...(typeof message.conversationId === "string" ? { threadId: message.conversationId } : {}), recipients: recipients(message), notifyPush: !initial });
      }
      const next = body["@odata.nextLink"];
      const delta = body["@odata.deltaLink"];
      if (typeof next === "string" && next) {
        url = safeDeltaUrl(next);
        if (items.length < 20 && page + 1 < MAX_DELTA_PAGES) continue;
        return { items, cursor: initial ? "initial:" + url.href : url.href, more: true };
      }
      if (typeof delta === "string" && delta) return { items, cursor: safeDeltaUrl(delta).href };
      throw new OutlookMailError("mail_sync_invalid", 502);
    }
    return { items, cursor: initial ? "initial:" + url.href : url.href, more: true };
  },

  /** Graph change notifications for new inbox mail, renewing subscription `id` when it still exists. */
  async subscribe(accessToken, { id, outlookUrl: notificationUrl, clientState, expiresAt }) {
    const expirationDateTime = new Date(expiresAt).toISOString();
    const headers = { ...bearer(accessToken), "content-type": "application/json" };
    let response;
    if (id) {
      try {
        response = await request(graphUrl(`/subscriptions/${encodeURIComponent(input(id))}`), {
          method: "PATCH", headers, body: JSON.stringify({ expirationDateTime }),
        });
      } catch (error) {
        if (error.status !== 404) throw error;
      }
    }
    response ||= await request(graphUrl("/subscriptions"), {
      method: "POST", headers,
      body: JSON.stringify({
        changeType: "created", notificationUrl: input(notificationUrl), resource: "me/mailFolders('inbox')/messages",
        expirationDateTime, clientState: input(clientState),
      }),
    });
    let body;
    try { body = await response.json(); } catch { throw new OutlookMailError("mail_subscription_invalid", 502); }
    const expires = Date.parse(body?.expirationDateTime);
    if (typeof body?.id !== "string" || !body.id || !Number.isFinite(expires)) throw new OutlookMailError("mail_subscription_invalid", 502);
    return { id: body.id, expiresAt: expires };
  },

  async getRaw(accessToken, id) {
    const messageId = input(id, "mail_invalid_message_id");
    const response = await request(graphUrl(`/me/messages/${encodeURIComponent(messageId)}/$value`), { headers: bearer(accessToken) });
    const announced = Number(response.headers.get("content-length"));
    if (Number.isFinite(announced) && announced > MAX_RAW_BYTES) throw new OutlookMailError("mail_message_too_large", 413);
    const reader = response.body?.getReader();
    if (!reader) throw new OutlookMailError("mail_raw_invalid", 502);
    const chunks = [];
    let length = 0;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        length += value.byteLength;
        if (length > MAX_RAW_BYTES) { await reader.cancel(); throw new OutlookMailError("mail_message_too_large", 413); }
        chunks.push(value);
      }
    } catch (error) {
      if (error instanceof OutlookMailError) throw error;
      throw new OutlookMailError("mail_provider_unavailable", 503);
    }
    const raw = new Uint8Array(length);
    let offset = 0;
    for (const chunk of chunks) { raw.set(chunk, offset); offset += chunk.byteLength; }
    return raw;
  },

  async sendRaw(accessToken, { raw, threadId, replyId, from }) {
    if (!(raw instanceof Uint8Array) || !raw.byteLength) throw new OutlookMailError("mail_invalid_raw", 400);
    if (threadId !== undefined) input(threadId, "mail_invalid_thread_id");
    if (replyId !== undefined) input(replyId, "mail_invalid_reply_id");
    if (from !== undefined) input(from, "mail_invalid_from");
    const endpoint = replyId ? `/me/messages/${encodeURIComponent(replyId)}/reply` : "/me/sendMail";
    await request(graphUrl(endpoint), { method: "POST", headers: { ...bearer(accessToken), "content-type": "text/plain" }, body: bytesToBase64(raw) });
    return {};
  },
};
