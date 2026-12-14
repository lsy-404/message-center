import { gmailMail } from "./gmail-mail.js";
import { outlookMail } from "./outlook-mail.js";

const PROVIDERS = Object.freeze({ gmail: gmailMail, outlook: outlookMail });
const LABELS = { gmail: "Gmail", outlook: "Outlook" };
const ENCODER = new TextEncoder();
const DECODER = new TextDecoder();
// The minute cron polls once a minute; a little under a minute keeps every tick due.
const SYNC_INTERVAL = 300_000;
const LEASE_DURATION = 6 * 60_000;
const SYNC_BUDGET = 3 * 60_000;
const PUSH_RETRY = 60 * 60_000;
const PUSH_LIFETIME = 3 * 24 * 60 * 60_000;
const PUSH_RENEW_BEFORE = 24 * 60 * 60_000;
const IDENTITY_INTERVAL = 24 * 60 * 60_000;
const IDENTITY_RETRY = 60 * 60_000;
const MAX_ALIAS_COUNT = 20;
// Outlook adds no Delivered-To of its own, so only a forward's X-Forwarded-To names its delivery address.
const DELIVERY_HEADERS = { gmail: ["x-original-to", "delivered-to"], outlook: ["x-original-to", "x-forwarded-to"] };
const ADDRESS = /^[a-z0-9.!#$%&'*+/=?^_{|}~-]+@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;

export function mailAddress(value) {
  const address = String(value || "").trim().toLowerCase();
  return address.length <= 254 && ADDRESS.test(address) ? address : "";
}

function addresses(values) {
  return Array.isArray(values) ? [...new Set(values.map(mailAddress).filter(Boolean))].slice(0, MAX_ALIAS_COUNT) : [];
}

function storedAddresses(value) {
  return addresses(JSON.parse(value || "[]"));
}

export function mailMergeKey(messageId) {
  const core = String(messageId || "").replace(/^[ <>\t\r\n]+|[ <>\t\r\n]+$/g, "");
  if (!core) return null;
  const at = core.indexOf("@");
  return "<" + (at > 0 ? core.slice(0, at) + core.slice(at).toLowerCase() : core) + ">";
}

/** Addresses this mailbox may send from. */
export function accountAliases(account) {
  return storedAddresses(account.send_aliases).filter((address) => address !== account.address);
}

/** The mailbox address plus every address mail for it has been seen delivered to. */
export function knownAddresses(account) {
  return [...new Set([account.address, ...storedAddresses(account.discovered_aliases), ...storedAddresses(account.send_aliases)])];
}

export function deliveredAlias(account, headers) {
  for (const name of DELIVERY_HEADERS[account.provider] || []) {
    const value = (headers || []).find((header) => header.key === name)?.value;
    const address = mailAddress(String(value || "").match(/<([^<>]+)>/)?.[1] || value);
    if (address) return address;
  }
  return "";
}

export async function recordDiscoveredAlias(env, account, address) {
  if (!address || knownAddresses(account).includes(address)) return;
  const other = await env.DB.prepare(
    "SELECT 1 FROM mail_accounts WHERE owner_id = ? AND id != ? AND state != 'disconnected' AND address = ?",
  ).bind(account.owner_id, account.id, address).first();
  const current = storedAddresses(account.discovered_aliases);
  if (other || current.length >= MAX_ALIAS_COUNT) return;
  const next = JSON.stringify([...current, address]);
  await env.DB.prepare("UPDATE mail_accounts SET discovered_aliases = ? WHERE id = ? AND discovered_aliases = ?")
    .bind(next, account.id, account.discovered_aliases).run();
  account.discovered_aliases = next;
}

function providerConfig(env, name) {
  if (!Object.hasOwn(PROVIDERS, name)) return null;
  const prefix = name.toUpperCase() + "_MAIL";
  const clientId = env[prefix + "_CLIENT_ID"];
  const clientSecret = env[prefix + "_CLIENT_SECRET"];
  if (!clientId || !clientSecret || !env.MAIL_TOKEN_KEY) return null;
  return { adapter: PROVIDERS[name], clientId, clientSecret };
}

function configOrThrow(env, provider) {
  const config = providerConfig(env, provider);
  if (!config) throw new Error("mail_provider_unavailable");
  return config;
}

function base64url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function unbase64url(value) {
  return Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
}

function sha256(value) {
  return crypto.subtle.digest("SHA-256", ENCODER.encode(value));
}

function stateId() {
  return base64url(crypto.getRandomValues(new Uint8Array(32)));
}

function callbackUrl(base, provider) {
  return base + "/api/mail/oauth/" + provider + "/callback";
}

function accountView(account) {
  return {
    id: account.id, provider: account.provider, address: account.address,
    aliases: accountAliases(account),
    detectedAliases: knownAddresses(account).filter((address) => address !== account.address),
    state: account.state, lastError: account.last_error,
  };
}

export async function listMailAccounts(env, ownerId) {
  const providers = Object.fromEntries(Object.keys(PROVIDERS).map((name) => [name, Boolean(providerConfig(env, name))]));
  const rows = await env.DB.prepare(
    "SELECT * FROM mail_accounts WHERE owner_id = ? ORDER BY provider, address",
  ).bind(ownerId).all();
  const routing = await env.DB.prepare(
    "SELECT external_id FROM conversations WHERE connector_id = 'email-routing' AND external_id LIKE 'to:%' ORDER BY external_id LIMIT 100",
  ).all();
  return {
    providers, accounts: (rows.results || []).map(accountView),
    routingAddresses: (routing.results || []).map((row) => mailAddress(row.external_id.slice(3))).filter(Boolean),
  };
}

export async function startMailOAuth(env, ownerId, provider, base) {
  const { adapter, clientId } = configOrThrow(env, provider);
  const state = stateId();
  const verifier = stateId();
  const challenge = base64url(new Uint8Array(await sha256(verifier)));
  const url = adapter.authorizationUrl({ clientId, redirectUri: callbackUrl(base, provider), state, challenge });
  await env.DB.prepare(
    "INSERT INTO mail_oauth_states (state, owner_id, provider, verifier, expires_at) VALUES (?, ?, ?, ?, ?)",
  ).bind(state, ownerId, provider, verifier, Date.now() + 10 * 60_000).run();
  return url;
}

function tokenKey(env) {
  const bytes = unbase64url(env.MAIL_TOKEN_KEY || "");
  if (bytes.length !== 32) throw new Error("mail_key_invalid");
  return crypto.subtle.importKey("raw", bytes, "AES-GCM", false, ["encrypt", "decrypt"]);
}

async function seal(env, id, token) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const encrypted = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv, additionalData: ENCODER.encode(id) }, await tokenKey(env), ENCODER.encode(JSON.stringify(token)),
  );
  return base64url(iv) + "." + base64url(new Uint8Array(encrypted));
}

async function unseal(env, account) {
  const [iv, encrypted] = account.credential.split(".");
  const data = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: unbase64url(iv), additionalData: ENCODER.encode(account.id) },
    await tokenKey(env), unbase64url(encrypted),
  );
  return JSON.parse(DECODER.decode(data));
}

function normalizedToken(token, previousRefreshToken) {
  const refreshToken = token.refreshToken || previousRefreshToken;
  if (!refreshToken || !token.accessToken || !(token.expiresIn > 0)) throw new Error("mail_offline_access_required");
  return { refreshToken, accessToken: token.accessToken };
}

export async function finishMailOAuth(env, ownerId, provider, url) {
  const { adapter, clientId, clientSecret } = configOrThrow(env, provider);
  const state = url.searchParams.get("state") || "";
  if (!/^[a-zA-Z0-9_-]{43}$/.test(state)) throw new Error("mail_oauth_state_invalid");
  const proof = await env.DB.prepare(
    "DELETE FROM mail_oauth_states WHERE state = ? AND owner_id = ? AND provider = ? AND expires_at > ? RETURNING verifier",
  ).bind(state, ownerId, provider, Date.now()).first();
  if (!proof) throw new Error("mail_oauth_state_invalid");
  if (url.searchParams.has("error")) throw new Error("mail_oauth_denied");
  const code = url.searchParams.get("code");
  if (!code) throw new Error("mail_oauth_code_missing");
  const token = await adapter.exchangeCode({
    clientId, clientSecret, redirectUri: url.origin + url.pathname, code, verifier: proof.verifier,
  });
  const identity = await adapter.getIdentity(token.accessToken);
  const address = mailAddress(identity.address);
  if (!address || !identity.id) throw new Error("mail_identity_unavailable");
  const principal = base64url(new Uint8Array(await sha256(provider + "\n" + identity.id)));
  const id = "mail-" + provider + "-" + principal;
  const existing = await findMailAccount(env, id);
  if (existing && existing.owner_id !== ownerId) throw new Error("mail_account_already_linked");
  const previousToken = existing?.credential && !token.refreshToken ? await unseal(env, existing) : null;
  const credential = await seal(env, id, normalizedToken(token, previousToken?.refreshToken));
  const stamp = new Date().toISOString();
  await env.DB.batch([
    env.DB.prepare(
      "INSERT INTO connector_instances (id, kind, channel_label, account_label, display_name, mode, state, capabilities_json, last_seen_at, created_at, updated_at, agent_access) "
      + "VALUES (?, 'email', ?, ?, ?, 'webhook', 'online', ?, ?, ?, ?, 'none') "
      + "ON CONFLICT(id) DO UPDATE SET account_label = excluded.account_label, display_name = excluded.display_name, "
      + "state = 'online', last_seen_at = excluded.last_seen_at, updated_at = excluded.updated_at "
      + "WHERE EXISTS (SELECT 1 FROM mail_accounts WHERE id = excluded.id AND owner_id = ?)",
    ).bind(id, LABELS[provider], address, address, '["receive_text","receive_files","send_text"]', stamp, stamp, stamp, ownerId),
    env.DB.prepare(
      "INSERT INTO mail_accounts (id, owner_id, provider, address, discovered_aliases, send_aliases, identity_after, credential, access_expires_at) "
      + "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET address = excluded.address, "
      + "discovered_aliases = excluded.discovered_aliases, send_aliases = excluded.send_aliases, identity_after = excluded.identity_after, credential = excluded.credential, access_expires_at = excluded.access_expires_at, "
      + "token_lease = NULL, token_lease_until = 0, sync_lease = NULL, sync_lease_until = 0, sync_after = 0, push_after = 0, last_error = NULL, state = 'connected' "
      + "WHERE mail_accounts.owner_id = excluded.owner_id",
    ).bind(id, ownerId, provider, address, JSON.stringify(addresses([...identity.aliases, ...(existing ? knownAddresses(existing) : [])].filter((item) => mailAddress(item) !== address))),
      JSON.stringify(addresses(identity.sendAliases)), Date.now() + IDENTITY_INTERVAL, credential, Date.now() + token.expiresIn * 1000),
  ]);
  const connected = await findMailAccount(env, id);
  if (!connected || connected.owner_id !== ownerId) throw new Error("mail_account_already_linked");
  return id;
}

export async function findMailAccount(env, id) {
  return env.DB.prepare("SELECT * FROM mail_accounts WHERE id = ?").bind(id).first();
}

export async function disconnectMailAccount(env, ownerId, id) {
  const [changed] = await env.DB.batch([
    env.DB.prepare(
      "UPDATE mail_accounts SET credential = NULL, access_expires_at = 0, token_lease = NULL, token_lease_until = 0, "
      + "sync_lease = NULL, sync_lease_until = 0, state = 'disconnected', last_error = NULL WHERE id = ? AND owner_id = ?",
    ).bind(id, ownerId),
    env.DB.prepare(
      "UPDATE connector_instances SET state = 'offline' WHERE id = ? "
      + "AND EXISTS (SELECT 1 FROM mail_accounts WHERE id = ? AND owner_id = ?)",
    ).bind(id, id, ownerId),
  ]);
  if (!changed.meta?.changes) throw new Error("mail_account_not_found");
}

function mailProviderError(error) {
  const code = error?.code || error?.message;
  return typeof code === "string" && /^mail_[a-z0-9_]{1,64}$/.test(code) ? code : "mail_provider_unavailable";
}

function needsConsent(error) {
  return error?.status === 401 || mailProviderError(error) === "mail_oauth_invalid_grant";
}

async function mailboxAccess(env, id, config) {
  const account = await findMailAccount(env, id);
  if (account?.state === "reauthorize") throw new Error("mail_reauthorize_required");
  if (!account?.credential) throw new Error("mail_account_disconnected");
  const token = await unseal(env, account);
  if (account.access_expires_at > Date.now() + 60_000) return token.accessToken;
  const time = Date.now();
  const lease = crypto.randomUUID();
  const changed = await env.DB.prepare(
    "UPDATE mail_accounts SET token_lease = ?, token_lease_until = ? "
    + "WHERE id = ? AND credential = ? AND token_lease_until <= ? RETURNING id",
  ).bind(lease, time + 45_000, id, account.credential, time).first();
  if (!changed) throw new Error("mail_account_busy");
  try {
    const next = await config.adapter.refreshToken({ ...config, refreshToken: token.refreshToken });
    const normalized = normalizedToken(next, token.refreshToken);
    const credential = await seal(env, id, normalized);
    const updated = await env.DB.prepare(
      "UPDATE mail_accounts SET credential = ?, access_expires_at = ? WHERE id = ? AND token_lease = ? RETURNING id",
    ).bind(credential, Date.now() + next.expiresIn * 1000, id, lease).first();
    if (!updated) throw new Error("mail_account_busy");
    return normalized.accessToken;
  } catch (error) {
    if (needsConsent(error)) {
      await env.DB.prepare("UPDATE mail_accounts SET state = 'reauthorize', last_error = 'mail_reauthorize_required' WHERE id = ? AND token_lease = ?")
        .bind(id, lease).run();
    }
    throw error;
  } finally {
    await env.DB.prepare("UPDATE mail_accounts SET token_lease = NULL, token_lease_until = 0 WHERE id = ? AND token_lease = ?")
      .bind(id, lease).run();
  }
}

function rfcMessageId(value) {
  const match = String(value || "").trim();
  return /^<[^<>\s\x00-\x1f\x7f]{1,495}>$/.test(match) ? match : "";
}

function encodeSubject(value) {
  const parts = [];
  let part = "";
  let bytes = 0;
  for (const character of value) {
    const width = ENCODER.encode(character).byteLength;
    if (bytes + width > 39) {
      parts.push(part);
      part = "";
      bytes = 0;
    }
    part += character;
    bytes += width;
  }
  if (part) parts.push(part);
  return parts.map((word) => "=?UTF-8?B?" + btoa(String.fromCharCode(...ENCODER.encode(word))) + "?=").join("\r\n ");
}

export function buildMailMime({ from, to, subject, body, parentMessageId, references }) {
  const parent = rfcMessageId(parentMessageId);
  const referenceIds = [...new Set((String(references || "").match(/<[^<>\s]+>/g) || []).map(rfcMessageId).filter(Boolean))];
  const chain = referenceIds.filter((id) => id !== parent).slice(-12).concat(parent ? [parent] : []);
  const bytes = ENCODER.encode(body.replace(/\r\n?|\n/g, "\r\n"));
  const chunks = [];
  for (let i = 0; i < bytes.length; i += 57) {
    chunks.push(btoa(String.fromCharCode(...bytes.subarray(i, i + 57))));
  }
  return ENCODER.encode([
    "From: " + from, "To: " + to, "Subject: " + encodeSubject(subject),
    ...(parent ? ["In-Reply-To: " + parent, "References: " + chain.join("\r\n ")] : []),
    "MIME-Version: 1.0", "Content-Type: text/plain; charset=UTF-8", "Content-Transfer-Encoding: base64", "", ...chunks, "",
  ].join("\r\n"));
}

export async function sendMailThroughAccount(env, account, email, body) {
  if (account.state === "disconnected" || account.state === "reauthorize") throw new Error("mail_reauthorize_required");
  const config = configOrThrow(env, account.provider);
  const accessToken = await mailboxAccess(env, account.id, config);
  const raw = buildMailMime({ ...email, body });
  try {
    return await config.adapter.sendRaw(accessToken, { raw, threadId: email.threadId, replyId: email.providerId, from: email.from });
  } catch (error) {
    if (!error?.status || error.status >= 500) {
      const uncertain = new Error("mail_delivery_uncertain");
      uncertain.code = "mail_delivery_uncertain";
      throw uncertain;
    }
    throw new Error(mailProviderError(error));
  }
}

async function refreshIdentity(env, account, adapter, accessToken) {
  try {
    const identity = await adapter.getIdentity(accessToken);
    if (mailAddress(identity.address) !== account.address) throw new Error("mail_identity_changed");
    const discovered = JSON.stringify(addresses([...identity.aliases, ...storedAddresses(account.discovered_aliases)]));
    const sendAliases = JSON.stringify(addresses(identity.sendAliases));
    await env.DB.prepare("UPDATE mail_accounts SET discovered_aliases = ?, send_aliases = ?, identity_after = ? WHERE id = ?")
      .bind(discovered, sendAliases, Date.now() + IDENTITY_INTERVAL, account.id).run();
    account.discovered_aliases = discovered;
    account.send_aliases = sendAliases;
  } catch (error) {
    console.error("mail identity refresh failed", account.provider, error?.code || error?.message);
    await env.DB.prepare("UPDATE mail_accounts SET identity_after = ? WHERE id = ?").bind(Date.now() + IDENTITY_RETRY, account.id).run();
  }
}

export async function syncMailAccounts(env, ingest, accountId) {
  if (!env.MAIL_TOKEN_KEY || !Object.keys(PROVIDERS).some((provider) => providerConfig(env, provider))) return;
  const timestamp = Date.now();
  const query = accountId
    ? env.DB.prepare("SELECT * FROM mail_accounts WHERE id = ? AND credential IS NOT NULL AND state IN ('connected','fault')").bind(accountId)
    : env.DB.prepare("SELECT * FROM mail_accounts WHERE credential IS NOT NULL AND state IN ('connected','fault') AND sync_after <= ? ORDER BY sync_after LIMIT 4")
      .bind(timestamp);
  const result = await query.all();
  for (const candidate of result.results || []) {
    const config = providerConfig(env, candidate.provider);
    if (!config) continue;
    const time = Date.now();
    const lease = crypto.randomUUID();
    const account = await env.DB.prepare(
      "UPDATE mail_accounts SET sync_lease = ?, sync_lease_until = ? WHERE id = ? AND credential IS NOT NULL "
      + "AND state IN ('connected', 'fault') AND sync_lease_until <= ? RETURNING *",
    ).bind(lease, time + LEASE_DURATION, candidate.id, time).first();
    if (!account) continue;
    try {
      const accessToken = await mailboxAccess(env, account.id, config);
      if (account.identity_after <= time) await refreshIdentity(env, account, config.adapter, accessToken);
      let page = { cursor: account.sync_cursor, more: true };
      // A burst is read page after page in one run, each page's cursor kept, rather than one page per tick.
      while (page.more && Date.now() - time < SYNC_BUDGET) {
        page = await config.adapter.syncInbox(accessToken, page.cursor);
        for (const item of page.items) {
          let raw;
          try {
            raw = await config.adapter.getRaw(accessToken, item.id);
          } catch (error) {
            if (error.status === 404) continue;
            if (error.status !== 413) throw error;
          }
          await ingest(account, item, raw);
        }
        if (!page.more) break;
        const kept = await env.DB.prepare(
          "UPDATE mail_accounts SET sync_cursor = ?, sync_lease_until = ? WHERE id = ? AND sync_lease = ? RETURNING id",
        ).bind(page.cursor, Date.now() + LEASE_DURATION, account.id, lease).first();
        if (!kept) throw new Error("mail_sync_lease_lost");
      }
      const updated = await env.DB.prepare(
        "UPDATE mail_accounts SET sync_cursor = ?, sync_after = ?, sync_lease = NULL, sync_lease_until = 0, state = 'connected', last_error = NULL "
        + "WHERE id = ? AND sync_lease = ? RETURNING id",
      ).bind(page.cursor, Date.now() + (page.more ? 0 : SYNC_INTERVAL), account.id, lease).first();
      if (updated) {
        const stamp = new Date().toISOString();
        await env.DB.prepare("UPDATE connector_instances SET state = 'online', last_seen_at = ?, updated_at = ? WHERE id = ?")
          .bind(stamp, stamp, account.id).run();
      }
    } catch (error) {
      console.error("mail sync failed", account.provider, error?.code || error?.message, error?.status ?? "");
      const code = mailProviderError(error);
      const state = needsConsent(error) ? "reauthorize" : "fault";
      const updated = await env.DB.prepare(
        "UPDATE mail_accounts SET state = CASE WHEN state = 'reauthorize' THEN state ELSE ? END, last_error = ?, "
        + "sync_after = ?, sync_lease = NULL, sync_lease_until = 0 WHERE id = ? AND sync_lease = ? RETURNING id",
      ).bind(state, code, Date.now() + SYNC_INTERVAL, account.id, lease).first();
      if (updated) await env.DB.prepare("UPDATE connector_instances SET state = 'fault' WHERE id = ?").bind(account.id).run();
    }
  }
}

/** Creates or renews new-mail notifications for mailboxes whose turn has come, for each provider `targets` has a
 * destination for (`outlookUrl` for Graph, `topicName` for Gmail's Pub/Sub). */
export async function renewMailPush(env, targets) {
  const providers = Object.keys(PROVIDERS).filter((provider) => PROVIDERS[provider].subscribe && providerConfig(env, provider)
    && (provider === "gmail" ? targets.topicName : targets.outlookUrl));
  if (!env.MAIL_TOKEN_KEY || !providers.length) return;
  const time = Date.now();
  const due = await env.DB.prepare(
    `SELECT * FROM mail_accounts WHERE provider IN (${providers.map(() => "?").join(",")}) AND credential IS NOT NULL `
    + "AND state IN ('connected', 'fault') AND push_after <= ? ORDER BY push_after LIMIT 4",
  ).bind(...providers, time).all();
  for (const account of due.results || []) {
    const config = providerConfig(env, account.provider);
    const secret = account.push_secret || stateId();
    try {
      const accessToken = await mailboxAccess(env, account.id, config);
      const push = await config.adapter.subscribe(accessToken, {
        ...targets, id: account.push_id || undefined, clientState: secret, expiresAt: time + PUSH_LIFETIME,
      });
      await env.DB.prepare("UPDATE mail_accounts SET push_id = ?, push_secret = ?, push_after = ? WHERE id = ?")
        .bind(push.id, secret, push.expiresAt - PUSH_RENEW_BEFORE, account.id).run();
    } catch (error) {
      console.error("mail push subscription failed", account.provider, error?.code || error?.message, error?.status ?? "");
      await env.DB.prepare("UPDATE mail_accounts SET push_after = ? WHERE id = ?").bind(time + PUSH_RETRY, account.id).run();
    }
  }
}

/** The connected mailbox a Graph notification names, with the secret it must carry. */
export function findMailPushAccount(env, subscriptionId) {
  return env.DB.prepare(
    "SELECT id, push_secret FROM mail_accounts WHERE provider = 'outlook' AND push_id = ? AND credential IS NOT NULL "
    + "AND state IN ('connected', 'fault')",
  ).bind(subscriptionId).first();
}

/** The connected Gmail mailbox at `address`, which Gmail's notifications name. */
export function findGmailPushAccount(env, address) {
  return env.DB.prepare(
    "SELECT id FROM mail_accounts WHERE provider = 'gmail' AND address = ? AND credential IS NOT NULL AND state IN ('connected', 'fault')",
  ).bind(mailAddress(address)).first();
}

/** Marks the mailbox due so the next tick picks up what a running sync may already have passed. */
export function markMailDue(env, id) {
  return env.DB.prepare("UPDATE mail_accounts SET sync_after = 0 WHERE id = ?").bind(id).run();
}

export function cleanupMailOAuth(env) {
  return env.DB.prepare("DELETE FROM mail_oauth_states WHERE expires_at <= ?").bind(Date.now()).run();
}
