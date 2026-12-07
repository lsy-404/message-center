import { IMAGE_CACHE_CONTROL, IMAGE_SECURITY_HEADERS, imageFailure, loadRemoteImage } from "../image-proxy/fetch-image.js";
import { mailImageUrls, validImageSignature } from "./mail-images.js";

const PREFETCH_MAX_IMAGES = 20;
const PREFETCH_MAX_BYTES = 20 * 1024 * 1024;
const PREFETCH_CONCURRENCY = 4;
const STORED_PREFIX = "mail-images/";
const encoder = new TextEncoder();

// Region ids the UI may offer; each one needs its service binding to be usable.
const REGIONS = [
  { value: "us-east", label: "美国东部", binding: "IMAGE_PROXY_US_EAST" },
  { value: "eu-central", label: "欧洲", binding: "IMAGE_PROXY_EU_CENTRAL" },
  { value: "ap-northeast", label: "日本", binding: "IMAGE_PROXY_AP_NORTHEAST" },
  { value: "ap-east", label: "香港", binding: "IMAGE_PROXY_AP_EAST" },
];

export const AUTO_REGION = "auto";

export function availableImageRegions(env) {
  return [
    { value: AUTO_REGION, label: "自动" },
    ...REGIONS.filter((region) => typeof env[region.binding]?.fetch === "function")
      .map(({ value, label }) => ({ value, label })),
  ];
}

export function normalizeImageRegion(env, value) {
  const region = String(value || "");
  return availableImageRegions(env).some((item) => item.value === region) ? region : AUTO_REGION;
}

async function storedKey(target) {
  const digest = await crypto.subtle.digest("SHA-256", encoder.encode(target));
  return STORED_PREFIX + [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

function fetchThroughRegion(env, ctx, target, region) {
  const binding = REGIONS.find((item) => item.value === region)?.binding;
  const proxy = binding ? env[binding] : null;
  if (typeof proxy?.fetch !== "function") return loadRemoteImage(target, ctx);
  return proxy.fetch(`https://image-proxy.internal/i?u=${encodeURIComponent(target)}`);
}

async function loadImage(env, ctx, target, region) {
  const key = await storedKey(target);
  const stored = env.FILES ? await env.FILES.get(key).catch(() => null) : null;
  if (stored) {
    return new Response(stored.body, {
      status: 200,
      headers: {
        "content-type": stored.httpMetadata?.contentType || "application/octet-stream",
        "cache-control": IMAGE_CACHE_CONTROL,
        ...IMAGE_SECURITY_HEADERS,
      },
    });
  }
  let response;
  try { response = await fetchThroughRegion(env, ctx, target, normalizeImageRegion(env, region)); }
  catch { return imageFailure(502); }
  if (response.status !== 200) {
    await response.body?.cancel();
    return imageFailure([400, 404, 415].includes(response.status) ? response.status : 502);
  }
  return new Response(response.body, {
    status: 200,
    headers: {
      "content-type": response.headers.get("content-type") || "application/octet-stream",
      "cache-control": IMAGE_CACHE_CONTROL,
      ...IMAGE_SECURITY_HEADERS,
    },
  });
}

/** GET loader?u=<image url>&s=<signature>&r=<region>; the signature, not a session, authorises the request. */
export async function serveMailImage(request, env, ctx) {
  if (request.method !== "GET") return imageFailure(405);
  const params = new URL(request.url).searchParams;
  const target = params.get("u") || "";
  if (target.length > 4096 || !(await validImageSignature(env, target, params.get("s")))) return imageFailure(403);
  return loadImage(env, ctx, target, params.get("r"));
}

async function prefetchImage(env, ctx, target, region, budget) {
  const key = await storedKey(target);
  if (await env.FILES.head(key)) return;
  const response = await fetchThroughRegion(env, ctx, target, region);
  if (response.status !== 200) {
    await response.body?.cancel();
    return;
  }
  const bytes = await response.arrayBuffer();
  if (bytes.byteLength > budget.left) return;
  budget.left -= bytes.byteLength;
  await env.FILES.put(key, bytes, { httpMetadata: { contentType: response.headers.get("content-type") || "application/octet-stream" } });
}

/** Stores the remote images of a mail in R2 through the region; image failures are skipped. */
export async function prefetchMailImages(env, ctx, html, region) {
  if (!env.FILES || !String(env.MAIL_IMAGE_KEY || "")) return;
  const urls = (await mailImageUrls(html)).slice(0, PREFETCH_MAX_IMAGES);
  const budget = { left: PREFETCH_MAX_BYTES };
  const resolved = normalizeImageRegion(env, region);
  let next = 0;
  const worker = async () => {
    while (next < urls.length && budget.left > 0) {
      const target = urls[next++];
      try { await prefetchImage(env, ctx, target, resolved, budget); } catch { /* the image loads on demand instead */ }
    }
  };
  await Promise.all(Array.from({ length: Math.min(PREFETCH_CONCURRENCY, urls.length) }, worker));
}
