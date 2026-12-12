import { requestGroupSpace } from "./command-signal.js";

const reply = (value, status = 200) => Response.json(value, {
  status, headers: { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" },
});

const safeText = (value, max, required = false) => typeof value === "string" && value.length <= max &&
  (!required || value.length > 0) && !/[\u0000-\u001f\u007f-\u009f]/u.test(value);
const safeCursor = (value) => typeof value === "string" && value.length <= 128 && /^[A-Za-z0-9_.:-]*$/.test(value);
const validEntry = (entry) => entry && typeof entry === "object" && !Array.isArray(entry) &&
  safeText(entry.name, 500, true) && typeof entry.folder === "boolean" && safeText(entry.detail, 500) &&
  safeText(entry.at, 200) && safeText(entry.sender, 200) && typeof entry.canDownload === "boolean" &&
  (entry.downloads === undefined || safeText(entry.downloads, 200));

export async function groupSpace(env, conversationId, body) {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{7,199}$/.test(conversationId)) {
    return reply({ ok: false, error: "invalid_conversation" }, 400);
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) return reply({ ok: false, error: "invalid_group_space_request" }, 400);
  const folder = body.folder ?? "";
  const q = body.q ?? "";
  const cursor = body.cursor ?? "";
  const download = body.download ?? null;
  if (!safeText(folder, 200) || !safeText(q, 100) || (folder && q) || !safeCursor(cursor) ||
      (download !== null && (!validEntry(download) || download.folder || !download.canDownload))) {
    return reply({ ok: false, error: "invalid_group_space_request" }, 400);
  }
  const group = await env.DB.prepare(
    "SELECT c.connector_id,c.external_id,k.capabilities_json FROM conversations c " +
    "JOIN connector_instances k ON k.id=c.connector_id " +
    "JOIN conversation_profiles p ON p.connector_id=c.connector_id AND p.conversation_external_id=c.external_id " +
    "WHERE c.id=? AND k.kind='qq' AND k.mode='device_relay' AND p.conversation_type='group'"
  ).bind(conversationId).first();
  let capabilities;
  try { capabilities = JSON.parse(group?.capabilities_json || "[]"); } catch { capabilities = []; }
  if (!group || !Array.isArray(capabilities) || !capabilities.includes("receive_files")) {
    return reply({ ok: false, error: "group_not_found" }, 404);
  }
  const result = await requestGroupSpace(env, group.connector_id, {
    conversationExternalId: group.external_id, folder, q, cursor, download,
  });
  if (result?.ok !== true) {
    const allowed = new Set(["group_space_busy", "group_space_offline", "group_space_timeout", "group_space_changed", "group_space_unavailable", "media_too_large"]);
    const error = allowed.has(result?.error) ? result.error : "group_space_unavailable";
    return reply({ ok: false, error }, error === "group_space_busy" ? 409 : error === "media_too_large" ? 413 : 503);
  }
  if (download) {
    if (!safeText(result.externalId, 200, true)) return reply({ ok: false, error: "group_space_unavailable" }, 502);
    const file = await env.DB.prepare(
      "SELECT id,file_name,size_bytes FROM attachments WHERE connector_id=? AND conversation_external_id=? " +
      "AND external_id=? AND message_id IS NULL AND state='uploaded_inbound' AND object_key IS NOT NULL"
    ).bind(group.connector_id, group.external_id, result.externalId).first();
    if (!file || !safeText(file.id, 200, true) || !safeText(file.file_name, 500, true) ||
        !Number.isSafeInteger(file.size_bytes) || file.size_bytes < 1) {
      return reply({ ok: false, error: "group_space_unavailable" }, 502);
    }
    return reply({ ok: true, file: { id: file.id, name: file.file_name, size: file.size_bytes } });
  }
  if (!Array.isArray(result.items) || result.items.length > 200 || !result.items.every(validEntry) ||
      !safeText(result.total, 200) || !safeText(result.quota, 200) ||
      !(result.next === null || (safeCursor(result.next) && result.next.length > 0))) {
    return reply({ ok: false, error: "group_space_unavailable" }, 502);
  }
  const items = result.items.map(({ name, folder, detail, at, sender, downloads, canDownload }) => ({
    name, folder, detail, at, sender, ...(downloads === undefined ? {} : { downloads }), canDownload,
  }));
  return reply({ ok: true, items, total: result.total, quota: result.quota, next: result.next });
}

export async function conversationFiles(env, conversationId, params) {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{7,199}$/.test(conversationId)) {
    return reply({ ok: false, error: "invalid_conversation" }, 400);
  }
  const group = await env.DB.prepare(
    "SELECT k.capabilities_json FROM conversations c JOIN connector_instances k ON k.id=c.connector_id " +
    "JOIN conversation_profiles p ON p.connector_id=c.connector_id AND p.conversation_external_id=c.external_id " +
    "WHERE c.id=? AND k.kind='qq' AND p.conversation_type='group'"
  ).bind(conversationId).first();
  if (!group) return reply({ ok: false, error: "group_not_found" }, 404);
  const canFetch = JSON.parse(group.capabilities_json).includes("receive_files");
  const search = (params.get("q") || "").trim().slice(0, 160);
  const pattern = "%" + search.replace(/[!%_]/g, (c) => "!" + c) + "%";
  const offset = Math.max(0, Math.min(100000, Number.parseInt(params.get("offset"), 10) || 0));
  const page = await env.DB.prepare(
    "SELECT m.id, m.sender_name, m.occurred_at, m.direction, m.body, m.external_id, m.created_by, " +
    "a.id AS file_id, a.file_name, a.size_bytes, a.object_key IS NOT NULL AS available " +
    "FROM messages m LEFT JOIN attachments a ON a.message_id=m.id AND a.mime_type NOT LIKE 'image/%' " +
    "WHERE m.conversation_id=? AND m.queue_class!='filtered' AND COALESCE(m.delivery_state,'')!='recalled' " +
    "AND (a.id IS NOT NULL OR instr(m.body, '[文件]')>0) " +
    "AND (?='' OR a.file_name LIKE ? ESCAPE '!' OR m.body LIKE ? ESCAPE '!' OR m.sender_name LIKE ? ESCAPE '!') " +
    "ORDER BY m.occurred_at DESC, m.id DESC, a.id LIMIT 41 OFFSET ?"
  ).bind(conversationId, search, pattern, pattern, pattern, offset).all();
  const rows = page.results || [];
  const ids = rows.slice(0, 40).filter((r) => !r.available).map((r) => r.id);
  const status = new Map();
  if (ids.length) {
    const commands = await env.DB.prepare(
      "SELECT message_id,state FROM commands WHERE conversation_id=? AND kind='fetch_media' " +
      "AND message_id IN (" + ids.map(() => "?").join(",") + ") ORDER BY created_at"
    ).bind(conversationId, ...ids).all();
    for (const command of commands.results) status.set(command.message_id, command.state);
  }
  const items = [];
  for (const row of rows.slice(0, 40)) {
    const name = row.file_name || row.body.match(/\[文件\][ \t]*([^\n\r]+)/u)?.[1].trim();
    if (!name) continue;
    const local = row.direction === "inbound" || (!row.created_by && /:m\d+$/.test(row.external_id));
    items.push({
      id: row.id, name, sender: row.direction === "outbound" ? "自己" : row.sender_name,
      at: row.occurred_at, size: row.size_bytes, file: row.available ? row.file_id : null,
      canFetch: canFetch && local && !row.available, state: status.get(row.id) || null,
    });
  }
  return reply({ ok: true, items, next: rows.length > 40 ? offset + 40 : null });
}
