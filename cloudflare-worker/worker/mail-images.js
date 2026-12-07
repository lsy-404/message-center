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
      key: crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]),
    };
  }
  return cachedKey.key;
}

function base64url(buffer) {
  let binary = "";
  for (const byte of new Uint8Array(buffer)) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function proxyBase(value) {
  const raw = String(value || "").trim();
  if (!raw) return null;
  try {
    const url = new URL(/^https?:\/\//i.test(raw) ? raw : `https://${raw}`);
    return url.protocol === "https:" ? url.origin : null;
  } catch {
    return null;
  }
}

function proxyRewriter(env) {
  const base = proxyBase(env.MAIL_IMAGE_PROXY_URL);
  const secret = String(env.MAIL_IMAGE_KEY || "");
  if (!base || !secret) return null;
  const key = signingKey(secret);
  return async (value) => {
    const raw = String(value || "").trim();
    if (!/^(?:https?:)?\/\//i.test(raw) || raw.length > MAX_URL_LENGTH) return value;
    let target;
    try { target = new URL(raw.startsWith("//") ? `https:${raw}` : raw); } catch { return value; }
    if (target.origin === base) return value;
    const signature = await crypto.subtle.sign("HMAC", await key, encoder.encode(target.href));
    return `${base}/i?u=${encodeURIComponent(target.href)}&s=${base64url(signature)}`;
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

// Returns the HTML unchanged unless both the proxy URL and the signing key are configured.
export async function proxyMailImages(env, html) {
  const sign = proxyRewriter(env);
  if (!sign || !html) return html;
  let styleText = "";
  const rewriter = new HTMLRewriter()
    .on("img", attributeHandler("src", sign))
    .on("img, source", attributeHandler("srcset", (value) => rewriteSrcset(value, sign)))
    .on("video", attributeHandler("poster", sign))
    .on(BACKGROUND_TAGS, attributeHandler("background", sign))
    .on("[style]", attributeHandler("style", (value) => rewriteCss(value, sign)))
    .on("style", {
      async text(chunk) {
        styleText += chunk.text;
        if (!chunk.lastInTextNode) return chunk.remove();
        const css = styleText;
        styleText = "";
        chunk.replace(await rewriteCss(css, sign), { html: true });
      },
    });
  return rewriter.transform(new Response(html)).text();
}
