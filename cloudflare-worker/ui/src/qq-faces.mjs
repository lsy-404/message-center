// Splits message text into plain text and QQ face tokens such as "[捂脸]".
// Names found in the face table become images; names found in the emoji table
// become their Unicode emoji; everything else stays text.

const TOKEN = /\[([^\[\]\s]{1,12})\]/g

/**
 * @typedef {{ faces: Record<string, string>, emoji: Record<string, string> }} QqFaceTable
 */

/** @param {string} text @param {QqFaceTable | null | undefined} table */
export function splitQqFaces(text, table) {
  const value = String(text ?? '')
  if (!table || !value.includes('[')) return [{ type: 'text', text: value }]
  const parts = []
  let last = 0
  const push = (part) => {
    const prev = parts[parts.length - 1]
    if (part.type === 'text' && prev?.type === 'text') prev.text += part.text
    else parts.push(part)
  }
  for (const match of value.matchAll(TOKEN)) {
    const name = match[1]
    const id = Object.hasOwn(table.faces ?? {}, name) ? table.faces[name] : null
    const emoji = Object.hasOwn(table.emoji ?? {}, name) ? table.emoji[name] : null
    if (!id && !emoji) continue
    if (match.index > last) push({ type: 'text', text: value.slice(last, match.index) })
    push(id ? { type: 'face', name, id } : { type: 'text', text: emoji })
    last = match.index + match[0].length
  }
  if (last < value.length) push({ type: 'text', text: value.slice(last) })
  return parts.length ? parts : [{ type: 'text', text: value }]
}
