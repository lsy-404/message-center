<script setup lang="ts">
import { FluentButton, FluentDialog, FluentNotice, FluentSelect } from '@platform-kit/fluent/vue'
import { MailAvatar, provideMailLocale, provideMailMessages, zhCN } from '@platform-kit/mail'
import { ref } from 'vue'
import { MAIL_PROVIDERS, type ImageMode, type MailAccount, type MailAccounts, type MailProvider } from './accounts'
import { mailErrorText } from './errors'

const props = defineProps<{ accounts: MailAccounts }>()
const emit = defineEmits<{ notify: [text: string] }>()

provideMailMessages(() => zhCN)
provideMailLocale('zh-CN')

const STATE_LABELS: Record<string, string> = {
  connected: '已连接',
  fault: '同步异常',
  reauthorize: '需要重新授权',
  disconnected: '已断开',
}

const disconnecting = ref<MailAccount | null>(null)
const busy = ref(false)

function providerLabel(provider: MailProvider) {
  return MAIL_PROVIDERS.find((item) => item.id === provider)?.label ?? provider
}

async function run(action: () => Promise<void>, done = '') {
  try {
    await action()
    if (done) emit('notify', done)
  } catch (error) {
    emit('notify', mailErrorText(error))
  }
}

function connect(provider: MailProvider) {
  return run(() => props.accounts.connect(provider))
}

function refresh() {
  return run(() => props.accounts.load())
}

const IMAGE_MODES: { value: ImageMode, label: string }[] = [
  { value: 'prefetch', label: '自动（收到邮件立刻）' },
  { value: 'auto', label: '自动（按需）' },
  { value: 'manual', label: '手动' },
]
const IMAGE_MODE_HINTS: Record<ImageMode, string> = {
  prefetch: '收到邮件时就由服务器经所选区域取下远程图片并保存，之后打开邮件直接显示，发件方只会在收信时看到服务器。',
  auto: '不预取；打开邮件时自动经所选区域加载图片，不再询问。',
  manual: '默认隐藏远程图片，点“显示图片”后才经所选区域加载。',
}

function saveImageSettings(patch: { imageMode?: ImageMode, imageRegion?: string }) {
  return run(() => props.accounts.saveSettings(patch), '图片设置已保存')
}

async function confirmDisconnect() {
  const account = disconnecting.value
  if (!account) return
  busy.value = true
  await run(() => props.accounts.disconnect(account), '邮箱已断开，已导入的邮件仍可查看')
  busy.value = false
  disconnecting.value = null
}
</script>

<template>
  <section class="push-panel mail-accounts" aria-label="邮箱接入">
    <h2>邮箱接入</h2>
    <p>连接 Gmail 或 Outlook 后，来信会出现在“邮件”中；回复和写信可以选择该邮箱允许的发件地址。</p>
    <div class="push-actions">
      <FluentButton
        v-for="(provider, index) in MAIL_PROVIDERS"
        :key="provider.id"
        :tone="index === 0 ? 'primary' : 'secondary'"
        type="button"
        :disabled="accounts.loading.value || !accounts.providers.value[provider.id]"
        @click="connect(provider.id)"
      >连接 {{ provider.label }}</FluentButton>
      <FluentButton type="button" tone="subtle" :busy="accounts.loading.value" @click="refresh">刷新</FluentButton>
    </div>
    <FluentNotice v-if="!accounts.loading.value && !accounts.providers.value.gmail && !accounts.providers.value.outlook" tone="info">
      服务器没有配置邮箱 OAuth 接入。
    </FluentNotice>
    <ul v-if="accounts.accounts.value.length" class="mail-account-list">
      <li v-for="account in accounts.accounts.value" :key="account.id" class="mail-account" :data-state="account.state">
        <header class="mail-account-head">
          <MailAvatar :name="account.address" :size="36" />
          <div class="mail-account-title">
            <strong>{{ account.address }}</strong>
            <span>{{ providerLabel(account.provider) }} · {{ STATE_LABELS[account.state] ?? account.state }}</span>
          </div>
          <FluentButton type="button" tone="subtle" @click="connect(account.provider)">重新授权</FluentButton>
          <FluentButton v-if="account.state !== 'disconnected'" type="button" tone="subtle" @click="disconnecting = account">断开</FluentButton>
        </header>
        <FluentNotice v-if="account.state === 'reauthorize'" tone="warning">授权已失效，点“重新授权”恢复同步和发信。</FluentNotice>
        <FluentNotice v-else-if="account.lastError" tone="danger">{{ mailErrorText(account.lastError) }}</FluentNotice>
        <p v-if="account.detectedAliases.length" class="mail-account-hint">
          已识别的收件地址：{{ account.detectedAliases.join('、') }}
          <template v-if="account.aliases.length">；可作发件地址：{{ account.aliases.join('、') }}</template>
        </p>
      </li>
    </ul>
    <p v-if="accounts.routingAddresses.value.length" class="mail-account-hint">
      Email Routing 已收到邮件的地址（可作发件地址，回复时使用）：{{ accounts.routingAddresses.value.join('、') }}
    </p>
    <h3>邮件图片</h3>
    <FluentSelect
      :model-value="accounts.settings.value.imageMode"
      label="加载方式"
      :options="IMAGE_MODES"
      @update:model-value="(value: string) => saveImageSettings({ imageMode: value as ImageMode })"
    />
    <p class="mail-account-hint">{{ IMAGE_MODE_HINTS[accounts.settings.value.imageMode] }}</p>
    <FluentSelect
      :model-value="accounts.settings.value.imageRegion"
      label="默认加载区域"
      :options="accounts.settings.value.imageRegions"
      @update:model-value="(value: string) => saveImageSettings({ imageRegion: value })"
    />
    <p class="mail-account-hint">预取和未单独选择区域的阅读使用该区域；“自动”由主 Worker 直接取图。已预取的图片不受区域影响。</p>
    <FluentDialog :open="Boolean(disconnecting)" label="断开邮箱" @close="disconnecting = null">
      <template #title>断开 {{ disconnecting?.address }}？</template>
      <p>断开后停止同步和发信，已导入的邮件会保留。</p>
      <template #footer>
        <FluentButton type="button" tone="subtle" @click="disconnecting = null">取消</FluentButton>
        <FluentButton type="button" tone="danger" :busy="busy" @click="confirmDisconnect">断开</FluentButton>
      </template>
    </FluentDialog>
  </section>
</template>

<style scoped>
.mail-account-list { display: flex; flex-direction: column; gap: 10px; margin: 4px 0 0; padding: 0; list-style: none; }
.mail-account {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--fluent-border);
  border-radius: var(--fluent-radius, 8px);
  background: var(--fluent-surface);
}
.mail-account-head { display: flex; align-items: center; gap: 10px; }
.mail-account-title { display: flex; flex: 1; min-width: 0; flex-direction: column; }
.mail-account-title strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mail-account-title span { color: var(--fluent-muted); font-size: 12px; }
.mail-account[data-state='fault'] .mail-account-title span,
.mail-account[data-state='reauthorize'] .mail-account-title span { color: var(--fluent-warning, var(--fluent-muted)); }
.mail-account-hint { margin: 0; color: var(--fluent-muted); font-size: 12px; }
</style>
