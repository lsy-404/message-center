const MODEL = "@cf/zai-org/glm-4.7-flash";
const TARGET = "zh-Hans";
const MAX_TOTAL_CHARS = 60000;
const MAX_BATCH_CHARS = 3500;
const MAX_BATCH_ITEMS = 40;
const CONCURRENCY = 3;
const SYSTEM_PROMPT = "You translate email text into Simplified Chinese. The user message is a JSON array of strings. "
  + "Reply with only a JSON array of the same length where item i is the translation of item i. "
  + "Keep URLs, email addresses, numbers, code and brand or product names unchanged. Never merge, split, reorder or omit items.";
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };

function decodeEntities(value) {
  return value.replace(/&(?:#(\d+)|#x([0-9a-f]+)|([a-z]+));/gi, (match, dec, hex, name) => {
    if (name) return ENTITIES[name.toLowerCase()] ?? match;
    const code = dec ? Number(dec) : parseInt(hex, 16);
    return code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : match;
  });
}

function escapeHtml(value) {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

const hasLetters = (value) => /\p{L}/u.test(value);

export function isChinese(value) {
  const letters = value.match(/\p{L}/gu) || [];
  if (!letters.length) return true;
  const han = letters.filter((char) => /\p{Script=Han}/u.test(char)).length;
  return han / letters.length >= 0.3;
}

async function htmlTextNodes(html) {
  const nodes = [];
  let skip = 0;
  let buffer = "";
  const rewriter = new HTMLRewriter()
    .on("head, script, style", { element(element) { skip += 1; element.onEndTag(() => { skip -= 1; }); } })
    .on("*", { text(chunk) {
      if (skip) return;
      buffer += chunk.text;
      if (!chunk.lastInTextNode) return;
      nodes.push(decodeEntities(buffer));
      buffer = "";
    } });
  await rewriter.transform(new Response(html)).text();
  return nodes;
}

async function replaceHtmlText(html, translations) {
  let skip = 0;
  let index = 0;
  let buffer = "";
  const rewriter = new HTMLRewriter()
    .on("head, script, style", { element(element) { skip += 1; element.onEndTag(() => { skip -= 1; }); } })
    .on("*", { text(chunk) {
      if (skip) return;
      buffer += chunk.text;
      chunk.remove();
      if (!chunk.lastInTextNode) return;
      const next = translations.get(index);
      index += 1;
      chunk.replace(next === undefined ? buffer : escapeHtml(next), { html: true });
      buffer = "";
    } });
  return await rewriter.transform(new Response(html)).text();
}

function parseList(output, length) {
  let value = output?.choices?.[0]?.message?.content ?? output?.response;
  if (typeof value === "string") {
    const text = value.replace(/<think>[\s\S]*?<\/think>/g, "").replace(/^\s*```(?:json)?\s*|\s*```\s*$/g, "").trim();
    try { value = JSON.parse(text); } catch { value = null; }
  }
  if (!Array.isArray(value) || value.length !== length || !value.every((item) => typeof item === "string")) return null;
  return value;
}

async function translateBatch(env, items) {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const output = await env.AI.run(MODEL, {
      messages: [{ role: "system", content: SYSTEM_PROMPT }, { role: "user", content: JSON.stringify(items) }],
      temperature: 0.2,
      max_completion_tokens: 8192,
      chat_template_kwargs: { enable_thinking: false },
    });
    const list = parseList(output, items.length);
    if (list) return list;
  }
  throw new Error("mail_translate_failed");
}

function batches(units) {
  const result = [];
  let current = [];
  let size = 0;
  for (const unit of units) {
    if (current.length && (size + unit.text.length > MAX_BATCH_CHARS || current.length >= MAX_BATCH_ITEMS)) {
      result.push(current);
      current = [];
      size = 0;
    }
    current.push(unit);
    size += unit.text.length;
  }
  if (current.length) result.push(current);
  return result;
}

async function translateUnits(env, units) {
  const groups = batches(units);
  let next = 0;
  const worker = async () => {
    while (next < groups.length) {
      const group = groups[next++];
      const list = await translateBatch(env, group.map((unit) => unit.text));
      group.forEach((unit, position) => { unit.result = list[position]; });
    }
  };
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, groups.length) }, worker));
}

function cacheKey(messageId) {
  return `mail-translations/${messageId}/${TARGET}/${MODEL.replace(/[^a-z0-9.-]+/gi, "_")}.json`;
}

/** Returns the message subject and body in Simplified Chinese, cached in R2 per message, language and model. */
export async function translateMailMessage(env, messageId, load) {
  if (!env.AI) throw new Error("mail_translate_unavailable");
  const key = cacheKey(messageId);
  const cached = await env.FILES.get(key);
  if (cached) return await cached.json();

  const message = await load();
  const html = typeof message.html === "string" ? message.html : "";
  const body = String(message.text || "");
  const nodes = html ? (await htmlTextNodes(html)).map((text, index) => ({ text, index })).filter((node) => hasLetters(node.text)) : [];
  const paragraphs = html ? [] : body.split(/\n{2,}/).filter((text) => hasLetters(text)).map((text) => ({ text }));
  const subject = hasLetters(message.subject || "") ? [{ text: String(message.subject) }] : [];
  const units = [...subject, ...nodes, ...paragraphs];
  const total = units.reduce((sum, unit) => sum + unit.text.length, 0);
  const sample = units.map((unit) => unit.text).join(" ");
  if (!units.length || isChinese(sample)) return { skipped: true };
  if (total > MAX_TOTAL_CHARS) throw new Error("mail_translate_too_large");

  await translateUnits(env, units);
  const result = { skipped: false, model: MODEL, subject: subject[0]?.result ?? null, html: null, text: null };
  if (html) {
    result.html = await replaceHtmlText(html, new Map(nodes.map((node) => [node.index, node.result])));
  } else {
    const done = new Map(paragraphs.map((unit) => [unit.text, unit.result]));
    result.text = body.split(/(\n{2,})/).map((part) => done.get(part) ?? part).join("");
  }
  await env.FILES.put(key, JSON.stringify(result), { httpMetadata: { contentType: "application/json" } });
  return result;
}
