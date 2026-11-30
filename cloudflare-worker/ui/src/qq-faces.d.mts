export type QqFaceTable = { faces: Record<string, string>; emoji: Record<string, string> }
export type QqFacePart = { type: 'text'; text: string } | { type: 'face'; name: string; id: string }
export function splitQqFaces(text: string, table: QqFaceTable | null | undefined): QqFacePart[]
