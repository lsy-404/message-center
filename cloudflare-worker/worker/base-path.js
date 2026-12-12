export const BASE_PATH = "/messages";

const MAIL_VIEW = BASE_PATH + "/mail";

function mailViewTarget(path, messageId) {
  if (path !== MAIL_VIEW) return "";
  return messageId && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{7,199}$/.test(messageId)
    ? MAIL_VIEW + "?mailMessage=" + encodeURIComponent(messageId)
    : MAIL_VIEW;
}

export function loginTarget(url) {
  const path = url.pathname === BASE_PATH + "/login"
    ? readMailLoginTarget(url)
    : mailViewTarget(url.pathname, url.searchParams.get("mailMessage"));
  return path ? "/login?next=" + encodeURIComponent(path) : "/login";
}

export function readMailLoginTarget(url) {
  const next = url.searchParams.get("next");
  if (!next?.startsWith(MAIL_VIEW)) return "";
  const target = new URL(next, url.origin);
  return mailViewTarget(target.pathname, target.searchParams.get("mailMessage"));
}
