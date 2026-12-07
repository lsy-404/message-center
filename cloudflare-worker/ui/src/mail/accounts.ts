import { computed, ref } from 'vue'

export type Api = <T>(path: string, options?: RequestInit) => Promise<T>

export type MailProvider = 'gmail' | 'outlook'

export type MailAccount = {
  id: string
  provider: MailProvider
  address: string
  /** Addresses the mailbox can send from. */
  aliases: string[]
  /** Addresses mail for this mailbox has arrived at. */
  detectedAliases: string[]
  state: 'connected' | 'fault' | 'reauthorize' | 'disconnected' | string
  lastError?: string | null
}

export const MAIL_PROVIDERS: readonly { id: MailProvider, label: string }[] = [
  { id: 'gmail', label: 'Gmail' },
  { id: 'outlook', label: 'Outlook' },
]

export type ImageMode = 'prefetch' | 'auto' | 'manual'

export type ImageRegion = { value: string, label: string }

export type MailSettings = { imageMode: ImageMode, imageRegion: string, imageRegions: ImageRegion[] }

const JSON_HEADERS = { 'content-type': 'application/json' }

export function accountAddresses(account: MailAccount) {
  return [...new Set([account.address, ...account.aliases].map((value) => value.trim().toLowerCase()).filter(Boolean))]
}

export function createMailAccounts(api: Api) {
  const providers = ref<Record<MailProvider, boolean>>({ gmail: false, outlook: false })
  const accounts = ref<MailAccount[]>([])
  const routingAddresses = ref<string[]>([])
  const loading = ref(false)
  const settings = ref<MailSettings>({ imageMode: 'prefetch', imageRegion: 'auto', imageRegions: [{ value: 'auto', label: '自动' }] })
  const sendable = computed(() => accounts.value.filter((account) => account.state === 'connected' || account.state === 'fault'))

  async function loadSettings() {
    settings.value = await api<MailSettings>('/api/mail/settings')
  }

  async function saveSettings(patch: Partial<Pick<MailSettings, 'imageMode' | 'imageRegion'>>) {
    settings.value = await api<MailSettings>('/api/mail/settings', {
      method: 'PUT', headers: JSON_HEADERS, body: JSON.stringify(patch),
    })
  }

  async function load() {
    loading.value = true
    void loadSettings().catch(() => {})
    try {
      const result = await api<{ providers: Record<MailProvider, boolean>, accounts: MailAccount[], routingAddresses: string[] }>('/api/mail/accounts')
      providers.value = { gmail: Boolean(result.providers.gmail), outlook: Boolean(result.providers.outlook) }
      accounts.value = result.accounts
      routingAddresses.value = result.routingAddresses
    } finally {
      loading.value = false
    }
  }

  async function connect(provider: MailProvider) {
    const result = await api<{ url: string }>('/api/mail/oauth/start', {
      method: 'POST', headers: JSON_HEADERS, body: JSON.stringify({ provider }),
    })
    window.top!.location.assign(result.url)
  }

  async function disconnect(account: MailAccount) {
    await api(`/api/mail/accounts/${encodeURIComponent(account.id)}`, { method: 'DELETE' })
    await load()
  }

  return { providers, accounts, routingAddresses, loading, sendable, settings, saveSettings, load, connect, disconnect }
}

export type MailAccounts = ReturnType<typeof createMailAccounts>
