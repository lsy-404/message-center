import { computed, ref } from 'vue'

export type Api = <T>(path: string, options?: RequestInit) => Promise<T>

export type MailProvider = 'gmail' | 'outlook'

export type MailAccount = {
  id: string
  provider: MailProvider
  address: string
  aliases: string[]
  state: 'connected' | 'fault' | 'reauthorize' | 'disconnected' | string
  lastError?: string | null
}

export const MAIL_PROVIDERS: readonly { id: MailProvider, label: string }[] = [
  { id: 'gmail', label: 'Gmail' },
  { id: 'outlook', label: 'Outlook' },
]

const JSON_HEADERS = { 'content-type': 'application/json' }

export function accountAddresses(account: MailAccount) {
  return [...new Set([account.address, ...account.aliases].map((value) => value.trim().toLowerCase()).filter(Boolean))]
}

export function createMailAccounts(api: Api) {
  const providers = ref<Record<MailProvider, boolean>>({ gmail: false, outlook: false })
  const accounts = ref<MailAccount[]>([])
  const loading = ref(false)
  const sendable = computed(() => accounts.value.filter((account) => account.state === 'connected' || account.state === 'fault'))

  async function load() {
    loading.value = true
    try {
      const result = await api<{ providers: Record<MailProvider, boolean>, accounts: MailAccount[] }>('/api/mail/accounts')
      providers.value = { gmail: Boolean(result.providers.gmail), outlook: Boolean(result.providers.outlook) }
      accounts.value = result.accounts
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

  async function saveAliases(account: MailAccount, aliases: string[]) {
    await api(`/api/mail/accounts/${encodeURIComponent(account.id)}`, {
      method: 'PUT', headers: JSON_HEADERS, body: JSON.stringify({ aliases: [account.address, ...aliases] }),
    })
    await load()
  }

  return { providers, accounts, loading, sendable, load, connect, disconnect, saveAliases }
}

export type MailAccounts = ReturnType<typeof createMailAccounts>
