<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import AppIcon from './AppIcon.vue'

type Stamp = { id: string; occurredAt: string }
type Hour = { start: number; count: number; messageId: string }
const props = defineProps<{
  api: <T>(path: string, options?: RequestInit) => Promise<T>
  conversation: string
  contact: string
  channel: 'chat' | 'sms'
  connectorId: string
  messages: Stamp[]
  partial: boolean
  revision: string
  activeAt: string
  scrolling: boolean
}>()
const emit = defineEmits<{ locate: [messageId: string] }>()

function startOfHour(stamp: string | number) {
  return new Date(stamp).setMinutes(0, 0, 0)
}

const remote = shallowRef<Hour[]>([])
const failed = ref(false)
const loading = ref(false)
let request: AbortController | undefined
let scheduled: number | undefined
let nextRefresh = 0

function scheduleRefresh() {
  const wait = nextRefresh - performance.now()
  if (!props.partial || wait <= 0) void refresh()
  else if (scheduled === undefined) scheduled = window.setTimeout(refresh, wait)
}

async function refresh() {
  window.clearTimeout(scheduled)
  scheduled = undefined
  if (!props.partial) {
    nextRefresh = 0
    request?.abort()
    request = undefined
    remote.value = []
    failed.value = loading.value = false
    return
  }
  if (request) return
  // Coalesce bursts of inbox updates without delaying the first new count.
  if (remote.value.length) nextRefresh = performance.now() + 5_000
  const revision = props.revision
  const controller = new AbortController()
  request = controller
  const query = new URLSearchParams({ channel: props.channel, conversationId: props.conversation })
  if (props.contact) query.set('contactId', props.contact)
  if (props.connectorId) query.set('connectorId', props.connectorId)
  loading.value = true
  failed.value = false
  try {
    const data = await props.api<{ segments: Hour[] }>('/api/messages/timeline?' + query, { signal: controller.signal })
    if (!controller.signal.aborted) remote.value = data.segments
  } catch {
    if (!controller.signal.aborted) failed.value = true
  } finally {
    if (request === controller && !controller.signal.aborted) {
      request = undefined
      loading.value = false
      if (revision !== props.revision) scheduleRefresh()
    }
  }
}
watch([() => props.partial, () => props.revision], scheduleRefresh, { immediate: true })
defineExpose({ refresh })

const hours = computed(() => {
  const result: Hour[] = []
  function add(stamp: number | string, messageId: string, count: number) {
    const start = startOfHour(stamp)
    const previous = result.at(-1)
    if (previous?.start === start) previous.count += count
    else if (Number.isFinite(start)) result.push({ start, count, messageId })
  }
  if (props.partial) {
    for (const segment of remote.value) add(segment.start, segment.messageId, segment.count)
  } else {
    for (const message of props.messages) add(message.occurredAt, message.id, 1)
  }
  return result
})
const pad = (v: number) => String(v).padStart(2, '0')
function label(hour: Hour) {
  const date = new Date(hour.start)
  return `${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}
function description(hour: Hour) {
  const date = new Date(hour.start)
  return `${date.getFullYear()}/${label(hour)} 时段 · ${hour.count} 条消息`
}

const container = ref<HTMLElement>()
const track = ref<HTMLElement>()
const menu = ref<HTMLElement>()
const toggle = ref<HTMLButtonElement>()
const expanded = ref(false)
const trackHeight = ref(0)
const preview = ref<number | null>(null)
const last = computed(() => hours.value.length - 1)
const current = computed(() => {
  const start = startOfHour(props.activeAt)
  const index = hours.value.findIndex(hour => hour.start >= start)
  return index < 0 ? last.value : index
})
const selected = computed(() => preview.value ?? current.value)
const position = (index: number) => last.value > 0 ? (100 * index / last.value) + '%' : '50%'
const ticks = computed(() => {
  const end = last.value
  if (end < 0) return []
  if (!end) return [0]
  const intervals = Math.min(end, Math.max(1, Math.floor(trackHeight.value / 44)))
  const spacing = Math.ceil(36 * end / Math.max(1, trackHeight.value))
  const labels = [current.value]
  for (let i = 0; i <= intervals; i++) {
    const index = Math.round(i * end / intervals)
    if (labels.every(label => Math.abs(label - index) >= spacing)) labels.push(index)
  }
  return labels.sort((a, b) => a - b)
})

function jump(index: number) {
  const hour = hours.value[index]
  if (!hour) return
  preview.value = null
  if (expanded.value) {
    expanded.value = false
    toggle.value?.focus({ preventScroll: true })
  }
  emit('locate', hour.messageId)
}

function previewPointer(event: PointerEvent) {
  const rect = track.value?.getBoundingClientRect()
  if (!rect?.height || last.value < 0) return
  const ratio = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))
  preview.value = Math.round(ratio * last.value)
}

function grab(event: PointerEvent) {
  if (!event.isPrimary || event.button !== 0) return
  track.value?.setPointerCapture(event.pointerId)
  previewPointer(event)
}

function release(event: PointerEvent) {
  if (!track.value?.hasPointerCapture(event.pointerId)) return
  previewPointer(event)
  track.value.releasePointerCapture(event.pointerId)
  jump(selected.value)
}

function navigate(event: KeyboardEvent) {
  const index = selected.value
  const page = Math.max(1, Math.round(hours.value.length / 10))
  const targets: Record<string, number> = {
    Home: 0, End: last.value, ArrowUp: index - 1, ArrowDown: index + 1,
    ArrowLeft: index - 1, ArrowRight: index + 1, PageUp: index - page, PageDown: index + page,
  }
  if (event.key in targets) {
    event.preventDefault()
    preview.value = Math.max(0, Math.min(last.value, targets[event.key]))
  } else if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    jump(index)
  } else if (event.key === 'Escape') preview.value = null
}

async function toggleMenu() {
  expanded.value = !expanded.value
  preview.value = null
  if (!expanded.value) return
  if (scheduled !== undefined) void refresh()
  await nextTick()
  const active = menu.value?.querySelector<HTMLButtonElement>('[aria-current="time"]')
  if (active && menu.value) {
    menu.value.scrollTop = active.offsetTop - (menu.value.clientHeight - active.offsetHeight) / 2
    active.focus({ preventScroll: true })
  }
}

function dismiss(event: Event) {
  if (expanded.value && !container.value?.contains(event.target as Node)) expanded.value = false
}
const observer = new ResizeObserver(([entry]) => { trackHeight.value = entry.contentRect.height })
watch(track, (element, old) => {
  if (old) observer.unobserve(old)
  if (element) observer.observe(element)
}, { flush: 'post' })
onMounted(() => {
  document.addEventListener('pointerdown', dismiss)
  document.addEventListener('focusin', dismiss)
})
onUnmounted(() => {
  window.clearTimeout(scheduled)
  request?.abort()
  observer.disconnect()
  document.removeEventListener('pointerdown', dismiss)
  document.removeEventListener('focusin', dismiss)
})
</script>

<template>
  <nav ref="container" class="timeline" aria-label="消息时间轴" :aria-busy="loading"
    @keydown.esc="expanded = false; toggle?.focus({ preventScroll: true })">
    <button v-if="failed" class="timeline-toggle" type="button" aria-label="重新加载消息时间轴" title="重新加载消息时间轴" @click="refresh()">
      <AppIcon name="refresh" :size="15" /><span>重新加载</span>
    </button>
    <button v-else ref="toggle" type="button" class="timeline-toggle" :disabled="!hours.length"
      :aria-expanded="expanded" aria-label="全部消息时段" title="查看全部时段" @click="toggleMenu">
      <AppIcon name="clock" :size="15" /><span>时间轴</span><span class="unit">按小时</span>
    </button>

    <div v-if="hours.length" class="scale" :class="{ single: !last }">
      <div ref="track" class="scrubber" role="slider" aria-label="消息时段，按方向键选择，回车定位"
        aria-orientation="vertical" :aria-valuemin="1" :aria-valuemax="hours.length"
        :aria-valuenow="selected + 1" :aria-valuetext="hours[selected] && description(hours[selected])" tabindex="0"
        @pointerdown="grab" @pointermove="previewPointer" @pointerup="release"
        @pointerleave="!track?.hasPointerCapture($event.pointerId) && (preview = null)"
        @pointercancel="preview = null" @keydown="navigate" @blur="preview = null">
        <i v-for="index in ticks" :key="index" class="dot" :class="{ active: index === current }"
          :style="{ top: position(index) }" />
        <span v-if="hours[selected]" class="preview" :class="{ reading: preview === null, scrolling }"
          :style="{ top: position(selected) }" aria-hidden="true">
          {{ label(hours[selected]) }} <b>{{ hours[selected].count }} 条</b>
        </span>
      </div>
      <button v-for="index in ticks" :key="hours[index].start" type="button" class="hour tick"
        :class="{ active: index === current }" :aria-current="index === current ? 'time' : undefined"
        :style="{ top: position(index) }" :title="description(hours[index])" :aria-label="description(hours[index])"
        @click="jump(index)">
        <time :datetime="new Date(hours[index].start).toISOString()">{{ label(hours[index]) }}</time>
        <span>{{ hours[index].count }}</span>
      </button>
    </div>

    <div v-if="expanded" ref="menu" class="hour-menu" aria-label="全部时段">
      <button v-for="(hour, index) in hours" :key="hour.start" type="button" class="hour"
        :aria-current="index === current ? 'time' : undefined" :title="description(hour)" :aria-label="description(hour)" @click="jump(index)">
        <time :datetime="new Date(hour.start).toISOString()">{{ label(hour) }}</time>
        <span>{{ hour.count }}</span>
      </button>
    </div>
  </nav>
</template>

<style scoped>
.timeline {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  min-height: 0;
  min-width: 0;
  padding: 10px 12px 0 4px;
  color: var(--text-secondary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.timeline button {
  display: flex;
  min-height: 0;
  align-items: center;
  border: 0;
  border-radius: 6px;
  box-shadow: none;
  font: inherit;
  background: transparent;
  color: inherit;
  cursor: pointer;
}
.timeline button:hover { background: var(--row-hover); color: var(--text-primary); }
.timeline-toggle { flex: none; height: 32px; padding: 0 6px; gap: 7px; }
.timeline-toggle span { font-weight: 600; }
.timeline-toggle .unit { margin-left: auto; font-size: 11px; font-weight: 400; color: var(--text-tertiary); }
.scale { position: relative; flex: 1; margin: 23px 0 25px; }
.scale.single { flex: 0 1 1px; }
.scrubber {
  position: absolute;
  inset: 0 auto 0 0;
  z-index: 1;
  width: 26px;
  outline-offset: 1px;
  cursor: ns-resize;
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
}
.scrubber::before, .scrubber::after { content: ""; position: absolute; }
.scrubber::before { inset: -17px 0; }
.scrubber::after { inset: -11px auto -11px 50%; width: 1px; background: var(--stroke-divider); }
.scrubber:focus-visible { outline: 2px solid var(--accent-base); border-radius: 6px; }
.dot {
  position: absolute;
  left: 50%;
  z-index: 1;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-tertiary);
  transform: translate(-45%, -50%);
  box-shadow: 0 0 0 3px var(--thread-bg);
  opacity: .68;
}
.dot.active { width: 9px; height: 9px; background: var(--accent-base); box-shadow: 0 0 0 4px var(--accent-soft); opacity: 1; }
.timeline .hour {
  gap: 6px;
  justify-content: space-between;
  padding: 0 6px;
  white-space: nowrap;
  font-size: 12px;
  line-height: 1.4;
}
.tick { position: absolute; left: 26px; right: 0; height: 32px; transform: translateY(-50%); }
.hour span { min-width: 23px; padding: 1px 4px; text-align: center; background: var(--row-hover); border-radius: 6px; font-size: 11px; }
.timeline .hour[aria-current="time"] { color: var(--accent-soft-text); background: var(--accent-soft); font-weight: 600; }
.hour[aria-current="time"] span { background: var(--accent-base); color: var(--accent-aa-text); }
.preview {
  position: absolute;
  right: 100%;
  transform: translateY(-50%);
  padding: 6px 10px;
  border: 1px solid var(--stroke-surface-flyout);
  border-radius: 7px;
  background: var(--flyout-bg);
  box-shadow: var(--shadow-soft);
  color: var(--text-primary);
  white-space: nowrap;
  pointer-events: none;
}
.preview b { padding-left: 6px; color: var(--accent-soft-text); }
.preview.reading { opacity: 0; }
.scrubber:focus-visible .preview { opacity: 1; }
.hour-menu {
  position: absolute;
  z-index: 3;
  inset: 46px 10px auto auto;
  width: 170px;
  padding: 5px;
  max-height: calc(100% - 54px);
  border-radius: 9px;
  border: 1px solid var(--stroke-surface-flyout);
  background: var(--flyout-bg);
  box-shadow: var(--shadow-soft);
  overflow-y: auto;
  overscroll-behavior: contain;
}
.hour-menu .hour { width: 100%; min-height: 38px; }
@container messages (max-width: 960px) {
  .timeline { padding: 8px 3px 0 0; }
  .timeline-toggle { justify-content: center; padding: 0; }
  .timeline .tick, .timeline-toggle span { display: none; }
  .scrubber { width: 100%; }
  .preview.reading { transition: opacity .15s .35s; }
  .preview.reading.scrolling { opacity: 1; transition: none; }
  .hour-menu { right: 6px; }
  .hour-menu .hour { min-height: 44px; }
}
</style>
