import { AUTO_REGION, availableImageRegions, normalizeImageRegion } from "./mail-image-loader.js";

export const IMAGE_MODES = ["prefetch", "auto", "manual"];
const DEFAULTS = { imageMode: "prefetch", imageRegion: AUTO_REGION };
const KEYS = { imageMode: "image_load_mode", imageRegion: "image_region" };

export async function readMailSettings(env) {
  const rows = (await env.DB.prepare("SELECT key, value FROM mail_settings").all()).results || [];
  const stored = new Map(rows.map((row) => [row.key, row.value]));
  const mode = stored.get(KEYS.imageMode);
  return {
    imageMode: IMAGE_MODES.includes(mode) ? mode : DEFAULTS.imageMode,
    imageRegion: normalizeImageRegion(env, stored.get(KEYS.imageRegion) ?? DEFAULTS.imageRegion),
  };
}

export async function saveMailSettings(env, patch) {
  const changes = [];
  if (patch.imageMode !== undefined) {
    if (!IMAGE_MODES.includes(patch.imageMode)) throw new Error("invalid_mail_setting");
    changes.push([KEYS.imageMode, patch.imageMode]);
  }
  if (patch.imageRegion !== undefined) {
    if (!availableImageRegions(env).some((item) => item.value === patch.imageRegion)) throw new Error("invalid_mail_setting");
    changes.push([KEYS.imageRegion, patch.imageRegion]);
  }
  const stamp = new Date().toISOString();
  if (changes.length) {
    await env.DB.batch(changes.map(([key, value]) => env.DB.prepare(`
      INSERT INTO mail_settings (key, value, updated_at) VALUES (?, ?, ?)
      ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
    `).bind(key, value, stamp)));
  }
  return readMailSettings(env);
}
