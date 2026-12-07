const MAX_BYTES = 10 * 1024 * 1024;
const MAX_REDIRECTS = 3;
const FETCH_TIMEOUT_MS = 15_000;
const IMAGE_TYPES = new Set([
  "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp",
  "image/x-icon", "image/vnd.microsoft.icon",
]);
const CACHE_CONTROL = "public, max-age=2592000, immutable";
const SECURITY_HEADERS = {
  "x-content-type-options": "nosniff",
  "content-security-policy": "default-src 'none'; sandbox",
  "referrer-policy": "no-referrer",
  "cross-origin-resource-policy": "cross-origin",
};

const encoder = new TextEncoder();
let cachedKey = null;

function fail(status) {
  return new Response(null, { status, headers: { "cache-control": "no-store", ...SECURITY_HEADERS } });
}

function signingKey(secret) {
  if (cachedKey?.secret !== secret) {
    cachedKey = {
      secret,
      key: crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"]),
    };
  }
  return cachedKey.key;
}

function base64urlBytes(value) {
  if (!/^[A-Za-z0-9_-]{43}$/.test(value)) return null;
  const binary = atob(value.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

async function validSignature(env, target, signature) {
  const bytes = base64urlBytes(signature);
  if (!bytes || !env.MAIL_IMAGE_KEY) return false;
  return crypto.subtle.verify("HMAC", await signingKey(env.MAIL_IMAGE_KEY), bytes, encoder.encode(target));
}

function privateIPv4(host) {
  const parts = host.split(".").map(Number);
  if (parts.length !== 4 || parts.some((part) => !Number.isInteger(part))) return false;
  const [a, b] = parts;
  return a === 0 || a === 10 || a === 127 || a >= 224 ||
    (a === 100 && b >= 64 && b <= 127) ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && (b === 168 || (b === 0 && parts[2] === 0))) ||
    (a === 198 && (b === 18 || b === 19));
}

function allowedTarget(url) {
  if (url.protocol !== "https:" && url.protocol !== "http:") return false;
  if (url.username || url.password) return false;
  if (url.port && url.port !== "80" && url.port !== "443") return false;
  const host = url.hostname.toLowerCase();
  if (!host || host.startsWith("[") || !host.includes(".")) return false;
  if (host === "localhost" || /\.(localhost|local|internal|lan|home|corp|intranet)\.?$/.test(host)) return false;
  return !privateIPv4(host);
}

async function fetchImage(initial) {
  let url = initial;
  for (let hop = 0; hop <= MAX_REDIRECTS; hop += 1) {
    if (!allowedTarget(url)) return null;
    const response = await fetch(url.href, {
      method: "GET",
      redirect: "manual",
      headers: { accept: "image/avif,image/webp,image/*;q=0.8", "user-agent": "Mozilla/5.0 (compatible; ImageProxy/1.0)" },
      signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
    if (response.status >= 300 && response.status < 400) {
      const location = response.headers.get("location");
      await response.body?.cancel();
      if (!location) return null;
      try { url = new URL(location, url); } catch { return null; }
      continue;
    }
    return response;
  }
  return null;
}

function capped(body) {
  let seen = 0;
  return body.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      seen += chunk.byteLength;
      if (seen > MAX_BYTES) controller.error(new Error("image_too_large"));
      else controller.enqueue(chunk);
    },
  }));
}

async function serveImage(request, env, ctx) {
  const params = new URL(request.url).searchParams;
  const target = params.get("u") || "";
  if (target.length > 4096 || !(await validSignature(env, target, params.get("s") || ""))) return fail(403);

  const cache = caches.default;
  const cacheKey = new Request(request.url, { method: "GET" });
  const hit = await cache.match(cacheKey);
  if (hit) return hit;

  let url;
  try { url = new URL(target); } catch { return fail(400); }
  let upstream;
  try { upstream = await fetchImage(url); } catch { return fail(502); }
  if (!upstream) return fail(502);
  if (!upstream.ok) {
    await upstream.body?.cancel();
    return fail(upstream.status === 404 ? 404 : 502);
  }

  const type = (upstream.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  const length = Number(upstream.headers.get("content-length") || 0);
  if (!IMAGE_TYPES.has(type) || length > MAX_BYTES || !upstream.body) {
    await upstream.body?.cancel();
    return fail(415);
  }

  const response = new Response(capped(upstream.body), {
    status: 200,
    headers: { "content-type": type, "cache-control": CACHE_CONTROL, ...SECURITY_HEADERS },
  });
  ctx.waitUntil(cache.put(cacheKey, response.clone()).catch(() => {}));
  return response;
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname !== "/i") return fail(404);
    if (request.method !== "GET") return fail(405);
    return serveImage(request, env, ctx);
  },
};
