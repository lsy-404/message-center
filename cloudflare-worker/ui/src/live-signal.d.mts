export type GroupHistoryPhase = 'ready' | 'more' | 'loading' | 'error' | 'offline'
export type GroupViewEvent = { t: 'viewer'; id: string | null } | { t: 'history'; id: string; phase: GroupHistoryPhase }
export function subscribeGroupView(listener: (event: GroupViewEvent) => void): () => void
export function groupViewHeader(action: 'open' | 'older' | 'renew'): string | undefined
export function leaveGroupView(): void

export function createLiveSignal(
  onChanged: () => void,
  url?: string,
  onDisconnect?: () => void,
  onGroupChanged?: () => void,
): {
  start(): void
  stop(): void
  connected(): boolean
}
