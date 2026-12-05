const MAX_PACKS = 20;
const MAX_IMAGES_PER_PACK = 100;
const MAX_FAVORITES = 200;
const MAX_NAME_CHARS = 20;
const MAX_IMAGE_BYTES = 3 * 1024 * 1024;
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);

const now = () => new Date().toISOString();

async function sha256Hex(bytes) {
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))]
    .map((value) => value.toString(16).padStart(2, "0")).join("");
}

function packName(value) {
  const name = typeof value === "string" ? value.normalize("NFKC").replace(/\s+/g, " ").trim() : "";
  if (!name || [...name].length > MAX_NAME_CHARS) throw new Error("invalid_pack_name");
  return name;
}

function imagePayload(row) {
  return { id: row.id, fileName: row.file_name, mimeType: row.mime_type, sizeBytes: row.size_bytes, sha256: row.sha256 };
}

async function requirePack(env, packId) {
  const pack = await env.DB.prepare("SELECT id, name FROM sticker_packs WHERE id = ?").bind(packId).first();
  if (!pack) throw new Error("sticker_pack_not_found");
  return pack;
}

async function readPacks(env) {
  const [packs, images, favorites] = await Promise.all([
    env.DB.prepare("SELECT id, name FROM sticker_packs ORDER BY position, created_at").all(),
    env.DB.prepare("SELECT * FROM sticker_pack_images ORDER BY position, created_at").all(),
    env.DB.prepare("SELECT * FROM sticker_favorites ORDER BY position DESC").all(),
  ]);
  const byPack = new Map();
  for (const row of images.results || []) {
    const list = byPack.get(row.pack_id) || [];
    list.push(imagePayload(row));
    byPack.set(row.pack_id, list);
  }
  return {
    packs: (packs.results || []).map((pack) => ({ id: pack.id, name: pack.name, images: byPack.get(pack.id) || [] })),
    favorites: (favorites.results || []).map(imagePayload),
  };
}

export async function stickerPackObjectKeys(env) {
  const rows = await env.DB.batch([
    env.DB.prepare("SELECT object_key FROM sticker_pack_images"),
    env.DB.prepare("SELECT object_key FROM sticker_favorites"),
  ]);
  return rows.flatMap((rowSet) => (rowSet.results || []).map((row) => row.object_key));
}

// Stores bytes under a fresh key and records the image; a repeated image in the same pack returns the existing row.
function checkImage(mimeType, bytes) {
  if (!IMAGE_TYPES.has(mimeType)) throw new Error("invalid_image_type");
  if (bytes.byteLength < 1 || bytes.byteLength > MAX_IMAGE_BYTES) throw new Error("invalid_image_size");
}

async function addImage(env, packId, fileName, mimeType, bytes) {
  await requirePack(env, packId);
  checkImage(mimeType, bytes);
  const digest = await sha256Hex(bytes);
  const existing = await env.DB.prepare("SELECT * FROM sticker_pack_images WHERE pack_id = ? AND sha256 = ?")
    .bind(packId, digest).first();
  if (existing) return { image: imagePayload(existing), created: false };
  const total = await env.DB.prepare("SELECT COUNT(*) AS total, COALESCE(MAX(position), 0) AS last FROM sticker_pack_images WHERE pack_id = ?")
    .bind(packId).first();
  if (Number(total?.total) >= MAX_IMAGES_PER_PACK) throw new Error("sticker_pack_full");
  const id = crypto.randomUUID();
  const objectKey = `sticker-packs/${id}`;
  await env.FILES.put(objectKey, bytes, { httpMetadata: { contentType: mimeType }, customMetadata: { sha256: digest } });
  try {
    await env.DB.prepare(`
      INSERT INTO sticker_pack_images (id, pack_id, object_key, file_name, mime_type, size_bytes, sha256, position, created_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    `).bind(id, packId, objectKey, fileName, mimeType, bytes.byteLength, digest, Number(total?.last || 0) + 1, now()).run();
  } catch (error) {
    await env.FILES.delete(objectKey).catch(() => {});
    throw error;
  }
  return {
    image: { id, fileName, mimeType, sizeBytes: bytes.byteLength, sha256: digest },
    created: true,
  };
}

// A favourite keeps its own copy of the bytes so it outlives the received message or series it came from.
async function addFavorite(env, fileName, mimeType, bytes) {
  checkImage(mimeType, bytes);
  const digest = await sha256Hex(bytes);
  const existing = await env.DB.prepare("SELECT * FROM sticker_favorites WHERE sha256 = ?").bind(digest).first();
  if (existing) return { image: imagePayload(existing), created: false };
  const total = await env.DB.prepare("SELECT COUNT(*) AS total, COALESCE(MAX(position), 0) AS last FROM sticker_favorites").first();
  if (Number(total?.total) >= MAX_FAVORITES) throw new Error("sticker_favorites_full");
  const id = crypto.randomUUID();
  const objectKey = `sticker-packs/${id}`;
  await env.FILES.put(objectKey, bytes, { httpMetadata: { contentType: mimeType }, customMetadata: { sha256: digest } });
  try {
    await env.DB.prepare(`
      INSERT INTO sticker_favorites (id, object_key, file_name, mime_type, size_bytes, sha256, position, created_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    `).bind(id, objectKey, fileName, mimeType, bytes.byteLength, digest, Number(total?.last || 0) + 1, now()).run();
  } catch (error) {
    await env.FILES.delete(objectKey).catch(() => {});
    throw error;
  }
  return { image: { id, fileName, mimeType, sizeBytes: bytes.byteLength, sha256: digest }, created: true };
}

async function addFavoriteFromStored(request, env, identity, h) {
  const body = await h.readJson(request, 4 * 1024);
  let row = null;
  if (typeof body?.attachmentId === "string") {
    row = await env.DB.prepare(`
      SELECT object_key, file_name FROM attachments
      WHERE id = ? AND message_id IS NOT NULL AND object_key IS NOT NULL
    `).bind(body.attachmentId).first();
    if (!row) throw new Error("attachment_not_found");
  } else if (typeof body?.imageId === "string") {
    row = await env.DB.prepare("SELECT object_key, file_name FROM sticker_pack_images WHERE id = ?").bind(body.imageId).first();
    if (!row) throw new Error("sticker_image_not_found");
  } else {
    throw new Error("invalid_favorite_source");
  }
  const object = await env.FILES.get(row.object_key);
  if (!object) throw new Error("sticker_image_not_found");
  const bytes = await object.arrayBuffer();
  const result = await addFavorite(env, h.cleanName(row.file_name, "sticker"), h.imageMime(new Uint8Array(bytes)), bytes);
  if (result.created) await h.audit(env, identity.id, "sticker_favorite_added", result.image.id, {});
  return h.json({ ok: true, image: result.image }, result.created ? 201 : 200);
}

async function uploadFavorite(request, env, identity, h) {
  if (Number(request.headers.get("content-length") || 0) > MAX_IMAGE_BYTES + 512 * 1024) throw new Error("request_too_large");
  const file = (await request.formData()).get("file");
  if (!(file instanceof File)) throw new Error("invalid_image_size");
  const bytes = await file.arrayBuffer();
  const result = await addFavorite(env, h.cleanName(file.name, "sticker"), h.imageMime(new Uint8Array(bytes)), bytes);
  if (result.created) await h.audit(env, identity.id, "sticker_favorite_added", result.image.id, {});
  return h.json({ ok: true, image: result.image }, result.created ? 201 : 200);
}

async function removeFavorite(env, identity, h, favoriteId) {
  const row = await env.DB.prepare("SELECT object_key FROM sticker_favorites WHERE id = ?").bind(favoriteId).first();
  if (!row) throw new Error("sticker_image_not_found");
  await env.DB.prepare("DELETE FROM sticker_favorites WHERE id = ?").bind(favoriteId).run();
  await env.FILES.delete(row.object_key).catch(() => {});
  await h.audit(env, identity.id, "sticker_favorite_removed", favoriteId, {});
  return h.json({ ok: true });
}

async function reorderImages(request, env, identity, h, packId) {
  await requirePack(env, packId);
  const ids = (await h.readJson(request, 16 * 1024))?.ids;
  const current = ((await env.DB.prepare("SELECT id FROM sticker_pack_images WHERE pack_id = ?").bind(packId).all())
    .results || []).map((row) => row.id);
  if (!Array.isArray(ids) || ids.length !== current.length || new Set(ids).size !== ids.length ||
      !ids.every((id) => current.includes(id))) throw new Error("invalid_image_order");
  await env.DB.batch(ids.map((id, index) =>
    env.DB.prepare("UPDATE sticker_pack_images SET position = ? WHERE id = ?").bind(index + 1, id)));
  await h.audit(env, identity.id, "sticker_images_reordered", packId, {});
  return h.json({ ok: true });
}

async function moveImage(request, env, identity, h, packId, imageId) {
  const target = (await h.readJson(request, 4 * 1024))?.packId;
  if (typeof target !== "string") throw new Error("sticker_pack_not_found");
  const row = await env.DB.prepare("SELECT sha256 FROM sticker_pack_images WHERE id = ? AND pack_id = ?")
    .bind(imageId, packId).first();
  if (!row) throw new Error("sticker_image_not_found");
  if (target === packId) return h.json({ ok: true });
  await requirePack(env, target);
  const stats = await env.DB.prepare(`
    SELECT COUNT(*) AS total, COALESCE(MAX(position), 0) AS last, SUM(sha256 = ?) AS same
    FROM sticker_pack_images WHERE pack_id = ?
  `).bind(row.sha256, target).first();
  if (Number(stats?.total) >= MAX_IMAGES_PER_PACK) throw new Error("sticker_pack_full");
  if (Number(stats?.same) > 0) throw new Error("sticker_already_in_pack");
  await env.DB.prepare("UPDATE sticker_pack_images SET pack_id = ?, position = ? WHERE id = ?")
    .bind(target, Number(stats?.last || 0) + 1, imageId).run();
  await h.audit(env, identity.id, "sticker_image_moved", imageId, { from: packId, to: target });
  return h.json({ ok: true });
}

async function createPack(request, env, identity, h) {
  const body = await h.readJson(request, 4 * 1024);
  const name = packName(body?.name);
  const total = await env.DB.prepare("SELECT COUNT(*) AS total, COALESCE(MAX(position), 0) AS last FROM sticker_packs").first();
  if (Number(total?.total) >= MAX_PACKS) throw new Error("too_many_sticker_packs");
  const id = crypto.randomUUID();
  const stamp = now();
  await env.DB.prepare("INSERT INTO sticker_packs (id, name, position, created_at, updated_at) VALUES (?, ?, ?, ?, ?)")
    .bind(id, name, Number(total?.last || 0) + 1, stamp, stamp).run();
  await h.audit(env, identity.id, "sticker_pack_created", id, { name });
  return h.json({ ok: true, pack: { id, name, images: [] } }, 201);
}

async function renamePack(request, env, identity, h, packId) {
  const name = packName((await h.readJson(request, 4 * 1024))?.name);
  await requirePack(env, packId);
  await env.DB.prepare("UPDATE sticker_packs SET name = ?, updated_at = ? WHERE id = ?").bind(name, now(), packId).run();
  await h.audit(env, identity.id, "sticker_pack_renamed", packId, { name });
  return h.json({ ok: true });
}

async function reorderPacks(request, env, identity, h) {
  const ids = (await h.readJson(request, 8 * 1024))?.ids;
  const current = ((await env.DB.prepare("SELECT id FROM sticker_packs").all()).results || []).map((row) => row.id);
  if (!Array.isArray(ids) || ids.length !== current.length || new Set(ids).size !== ids.length ||
      !ids.every((id) => current.includes(id))) throw new Error("invalid_pack_order");
  await env.DB.batch(ids.map((id, index) =>
    env.DB.prepare("UPDATE sticker_packs SET position = ? WHERE id = ?").bind(index + 1, id)));
  await h.audit(env, identity.id, "sticker_packs_reordered", null, {});
  return h.json({ ok: true });
}

async function deletePack(env, identity, h, packId) {
  await requirePack(env, packId);
  const keys = ((await env.DB.prepare("SELECT object_key FROM sticker_pack_images WHERE pack_id = ?").bind(packId).all())
    .results || []).map((row) => row.object_key);
  await env.DB.batch([
    env.DB.prepare("DELETE FROM sticker_pack_images WHERE pack_id = ?").bind(packId),
    env.DB.prepare("DELETE FROM sticker_packs WHERE id = ?").bind(packId),
  ]);
  if (keys.length) await env.FILES.delete(keys).catch(() => {});
  await h.audit(env, identity.id, "sticker_pack_deleted", packId, { images: keys.length });
  return h.json({ ok: true });
}

async function uploadImage(request, env, identity, h, packId) {
  if (Number(request.headers.get("content-length") || 0) > MAX_IMAGE_BYTES + 512 * 1024) throw new Error("request_too_large");
  const file = (await request.formData()).get("file");
  if (!(file instanceof File)) throw new Error("invalid_image_size");
  const bytes = await file.arrayBuffer();
  const mimeType = h.imageMime(new Uint8Array(bytes));
  const result = await addImage(env, packId, h.cleanName(file.name, "sticker"), mimeType, bytes);
  if (result.created) await h.audit(env, identity.id, "sticker_image_added", result.image.id, { packId });
  return h.json({ ok: true, image: result.image }, result.created ? 201 : 200);
}

async function collectAttachment(request, env, identity, h, packId) {
  const attachmentId = (await h.readJson(request, 4 * 1024))?.attachmentId;
  const row = typeof attachmentId === "string" ? await env.DB.prepare(`
    SELECT object_key, file_name FROM attachments
    WHERE id = ? AND message_id IS NOT NULL AND object_key IS NOT NULL
  `).bind(attachmentId).first() : null;
  if (!row) throw new Error("attachment_not_found");
  const object = await env.FILES.get(row.object_key);
  if (!object) throw new Error("attachment_not_found");
  const bytes = await object.arrayBuffer();
  const mimeType = h.imageMime(new Uint8Array(bytes));
  const result = await addImage(env, packId, h.cleanName(row.file_name, "sticker"), mimeType, bytes);
  if (result.created) await h.audit(env, identity.id, "sticker_image_collected", result.image.id, { packId, attachmentId });
  return h.json({ ok: true, image: result.image }, result.created ? 201 : 200);
}

async function removeImage(env, identity, h, packId, imageId) {
  const row = await env.DB.prepare("SELECT object_key FROM sticker_pack_images WHERE id = ? AND pack_id = ?")
    .bind(imageId, packId).first();
  if (!row) throw new Error("sticker_image_not_found");
  await env.DB.prepare("DELETE FROM sticker_pack_images WHERE id = ?").bind(imageId).run();
  await env.FILES.delete(row.object_key).catch(() => {});
  await h.audit(env, identity.id, "sticker_image_removed", imageId, { packId });
  return h.json({ ok: true });
}

async function downloadImage(env, h, imageId) {
  const row = await env.DB.prepare("SELECT * FROM sticker_pack_images WHERE id = ?").bind(imageId).first()
    || await env.DB.prepare("SELECT * FROM sticker_favorites WHERE id = ?").bind(imageId).first();
  if (!row) throw new Error("sticker_image_not_found");
  const object = await env.FILES.get(row.object_key);
  if (!object) throw new Error("sticker_image_not_found");
  return new Response(object.body, { headers: {
    "content-type": row.mime_type, "content-length": String(row.size_bytes),
    "content-disposition": `inline; filename*=UTF-8''${encodeURIComponent(row.file_name)}`,
    "cache-control": "private, max-age=86400", "x-content-type-options": "nosniff",
  }});
}

// Returns a Response for sticker-pack routes, or null when the path is not one of them.
// h: { json, readJson, audit, imageMime, cleanName } from the Worker entry.
export async function handleStickerPackRoute(request, env, identity, url, h) {
  const { pathname } = url;
  const method = request.method;
  const image = pathname.match(/^\/api\/sticker-images\/([a-zA-Z0-9-]+)$/);
  if (image && method === "GET") return await downloadImage(env, h, image[1]);
  if (pathname === "/api/sticker-favorites") {
    if (method !== "POST") return null;
    return (request.headers.get("content-type") || "").startsWith("multipart/form-data")
      ? await uploadFavorite(request, env, identity, h) : await addFavoriteFromStored(request, env, identity, h);
  }
  const favorite = pathname.match(/^\/api\/sticker-favorites\/([a-zA-Z0-9-]+)$/);
  if (favorite && method === "DELETE") return await removeFavorite(env, identity, h, favorite[1]);
  if (!pathname.startsWith("/api/sticker-packs")) return null;
  if (pathname === "/api/sticker-packs") {
    if (method === "GET") return h.json({ ok: true, ...await readPacks(env) });
    if (method === "POST") return await createPack(request, env, identity, h);
  }
  if (pathname === "/api/sticker-packs/order" && method === "PUT") return await reorderPacks(request, env, identity, h);
  const pack = pathname.match(/^\/api\/sticker-packs\/([a-zA-Z0-9-]+)$/);
  if (pack && method === "PUT") return await renamePack(request, env, identity, h, pack[1]);
  if (pack && method === "DELETE") return await deletePack(env, identity, h, pack[1]);
  const images = pathname.match(/^\/api\/sticker-packs\/([a-zA-Z0-9-]+)\/images$/);
  if (images && method === "POST") return await uploadImage(request, env, identity, h, images[1]);
  const collected = pathname.match(/^\/api\/sticker-packs\/([a-zA-Z0-9-]+)\/images\/from-attachment$/);
  if (collected && method === "POST") return await collectAttachment(request, env, identity, h, collected[1]);
  const order = pathname.match(/^\/api\/sticker-packs\/([a-zA-Z0-9-]+)\/images\/order$/);
  if (order && method === "PUT") return await reorderImages(request, env, identity, h, order[1]);
  const one = pathname.match(/^\/api\/sticker-packs\/([a-zA-Z0-9-]+)\/images\/([a-zA-Z0-9-]+)$/);
  if (one && method === "PUT") return await moveImage(request, env, identity, h, one[1], one[2]);
  if (one && method === "DELETE") return await removeImage(env, identity, h, one[1], one[2]);
  return null;
}
