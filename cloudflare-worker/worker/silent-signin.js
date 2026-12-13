import { BASE_PATH } from "./base-path.js";

export const SILENT_SCRIPT_PATH = "/signin.js";

const STYLE = "html,body{height:100%;margin:0}body{display:grid;place-items:center;font:14px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif;color:CanvasText;background:Canvas}" +
  ".s{display:flex;align-items:center;gap:12px;opacity:.72}.r{width:18px;height:18px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:r .8s linear infinite}" +
  "@keyframes r{to{transform:rotate(1turn)}}@media (prefers-reduced-motion:reduce){.r{animation:none}}";

function attribute(value) {
  return value.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

function page(meta, body, headers, frameAncestors) {
  const result = new Headers(headers);
  result.set("content-type", "text/html; charset=utf-8");
  result.set("cache-control", "no-store");
  result.set("referrer-policy", "no-referrer");
  result.set("x-content-type-options", "nosniff");
  result.set("x-frame-options", frameAncestors === "'self'" ? "SAMEORIGIN" : "DENY");
  result.set("content-security-policy", `default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors ${frameAncestors}`);
  const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark"><title>正在登录…</title>${meta}<style>${STYLE}</style><script src="${BASE_PATH}${SILENT_SCRIPT_PATH}" defer></script></head><body>${body}</body></html>`;
  return { html, headers: result };
}

/** Anonymous navigations get this page: a hidden prompt=none sign-in first, then a full redirect to the login route. */
export function silentSigninPage(loginPath, extraHeaders) {
  const { html, headers } = page(`<meta name="oidc-login" content="${attribute(BASE_PATH + loginPath)}">`,
    '<div class="s" role="status" aria-live="polite"><span class="r" aria-hidden="true"></span><span>正在登录…</span></div>', extraHeaders, "'none'");
  return new Response(html, { headers });
}

/** The callback renders this inside the hidden frame to hand the outcome to the parent page. */
export function silentFrameResult(frame, ok, extraHeaders) {
  const { html, headers } = page(`<meta name="oidc-result" content="${attribute(JSON.stringify({ frame, ok }))}">`, "", extraHeaders, "'self'");
  return new Response(html, { headers });
}

const SCRIPT = `(() => {
  const result = document.querySelector('meta[name="oidc-result"]');
  if (result) {
    if (window.parent !== window) window.parent.postMessage(Object.assign({ type: 'oidc-silent' }, JSON.parse(result.content)), location.origin);
    return;
  }
  const login = document.querySelector('meta[name="oidc-login"]').content;
  const original = location.href;
  const attempted = Number(sessionStorage.getItem('oidc-silent-messages-at')) || 0;
  if (Date.now() - attempted < 30000) {
    sessionStorage.removeItem('oidc-silent-messages-at');
    location.replace(login);
    return;
  }
  const id = crypto.randomUUID();
  const frame = document.createElement('iframe');
  let done = false;
  const finish = ok => {
    if (done) return;
    done = true; clearTimeout(timer); frame.remove();
    // A reported success that still leaves the page anonymous must not retry silently.
    if (ok) sessionStorage.setItem('oidc-silent-messages-at', String(Date.now()));
    location.replace(ok ? original : login);
  };
  const timer = setTimeout(() => finish(false), 8000);
  addEventListener('message', event => {
    const data = event.data;
    if (event.origin !== location.origin || event.source !== frame.contentWindow || !data || data.type !== 'oidc-silent' || data.frame !== id) return;
    finish(data.ok === true);
  });
  frame.addEventListener('load', () => setTimeout(() => finish(false), 1500));
  frame.hidden = true; frame.tabIndex = -1; frame.setAttribute('aria-hidden', 'true');
  frame.src = login + (login.includes('?') ? '&' : '?') + 'frame=' + id;
  document.body.append(frame);
})();
`;

export function silentScriptResponse() {
  return new Response(SCRIPT, { headers: {
    "content-type": "text/javascript; charset=utf-8",
    "cache-control": "no-cache",
    "x-content-type-options": "nosniff",
  } });
}
