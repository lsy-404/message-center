const encoder = new TextEncoder();
const CSS_URL = /url\(\s*(['"]?)(.*?)\1\s*\)/gi;
const SRCSET_SPLIT = /,(?=\s*(?:https?:)?\/\/)|,\s+/;
const MAX_URL_LENGTH = 4096;
const BACKGROUND_TAGS = "body, table, tr, td, th";
let cachedKey = null;

function signingKey(secret) {
  if (cachedKey?.secret !== secret) {
    cachedKey = {
      secret,
      key: crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]),
    };
  }
  return cachedKey.key;
}

function base64url(buffer) {
  let binary = "";
  for (const byte of new Uint8Array(buffer)) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function base64urlBytes(value) {
  if (!/^[A-Za-z0-9_-]{43}$/.test(value)) return null;
  const binary = atob(value.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

/** The absolute http(s) address of a remote image reference, or null for anything else. */
export function remoteImageUrl(value) {
  const raw = String(value || "").trim();
  if (!/^(?:https?:)?\/\//i.test(raw) || raw.length > MAX_URL_LENGTH) return null;
  try { return new URL(raw.startsWith("//") ? `https:${raw}` : raw).href; } catch { return null; }
}

export async function validImageSignature(env, target, signature) {
  const bytes = base64urlBytes(String(signature || ""));
  const secret = String(env.MAIL_IMAGE_KEY || "");
  if (!bytes || !secret) return false;
  return crypto.subtle.verify("HMAC", await signingKey(secret), bytes, encoder.encode(target));
}

function loaderRewriter(env, loaderUrl) {
  const secret = String(env.MAIL_IMAGE_KEY || "");
  if (!loaderUrl || !secret) return null;
  const key = signingKey(secret);
  return async (value) => {
    const href = remoteImageUrl(value);
    if (!href || href.startsWith(`${loaderUrl}?`)) return value;
    const signature = await crypto.subtle.sign("HMAC", await key, encoder.encode(href));
    return `${loaderUrl}?u=${encodeURIComponent(href)}&s=${base64url(signature)}`;
  };
}

async function replaceAsync(text, pattern, mapper) {
  const matches = [...text.matchAll(pattern)];
  const replacements = await Promise.all(matches.map((match) => mapper(...match)));
  let out = "";
  let last = 0;
  matches.forEach((match, index) => {
    out += text.slice(last, match.index) + replacements[index];
    last = match.index + match[0].length;
  });
  return out + text.slice(last);
}

async function rewriteCss(css, sign) {
  return replaceAsync(css, CSS_URL, async (whole, quote, value) => {
    const signed = await sign(value);
    return signed === value ? whole : `url(${quote}${signed}${quote})`;
  });
}

async function rewriteSrcset(value, sign) {
  const parts = await Promise.all(value.split(SRCSET_SPLIT).map(async (candidate) => {
    const [url, ...descriptor] = candidate.trim().split(/\s+/);
    return [await sign(url), ...descriptor].join(" ");
  }));
  return parts.join(", ");
}

function attributeHandler(name, transform) {
  return {
    async element(element) {
      const value = element.getAttribute(name);
      if (value) element.setAttribute(name, await transform(value));
    },
  };
}

async function mapMailImages(html, map) {
  let styleText = "";
  const rewriter = new HTMLRewriter()
    .on("img", attributeHandler("src", map))
    .on("img, source", attributeHandler("srcset", (value) => rewriteSrcset(value, map)))
    .on("video", attributeHandler("poster", map))
    .on(BACKGROUND_TAGS, attributeHandler("background", map))
    .on("[style]", attributeHandler("style", (value) => rewriteCss(value, map)))
    .on("style", {
      async text(chunk) {
        styleText += chunk.text;
        if (!chunk.lastInTextNode) return chunk.remove();
        const css = styleText;
        styleText = "";
        chunk.replace(await rewriteCss(css, map), { html: true });
      },
    });
  return rewriter.transform(new Response(html)).text();
}

/** Remote image addresses a mail refers to, in document order without repeats. */
export async function mailImageUrls(html) {
  if (!html) return [];
  const found = new Set();
  await mapMailImages(html, (value) => {
    const href = remoteImageUrl(value);
    if (href) found.add(href);
    return value;
  });
  return [...found];
}

// Returns the HTML unchanged unless the signing key is configured; loaderUrl is the absolute address of the loader route.
export async function proxyMailImages(env, html, loaderUrl) {
  const sign = loaderRewriter(env, loaderUrl);
  if (!sign || !html) return html;
  return mapMailImages(html, sign);
}
