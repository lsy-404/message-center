const reply = (value, status = 200) => Response.json(value, {
  status, headers: { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" },
});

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
