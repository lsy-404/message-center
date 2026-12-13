<script lang="ts">
let playing: HTMLAudioElement | undefined
let playIntent = 0
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { appPath } from './base'
import AppIcon from './AppIcon.vue'

const props = defineProps<{
  file?: { id: string, fileName: string, sizeBytes?: number | null }
  preview?: File
  label?: string
  fetchVoice?: (signal: AbortSignal) => Promise<void>
  unavailable?: string
}>()

const player = ref<HTMLAudioElement>()
const downloadLink = ref<HTMLAnchorElement>()
const previewUrl = props.preview && URL.createObjectURL(props.preview)
const source = computed(() => previewUrl || (props.file && appPath(`/api/files/${encodeURIComponent(props.file.id)}`)))
const busy = ref(false)
const active = ref(false)
const elapsed = ref(0)
const duration = ref(0)
const rate = ref(1)
const error = ref('')
const lifetime = new AbortController()
const length = computed(() => {
  if (duration.value) return duration.value
  const file = props.file
  // Node recordings are mono 24 kHz PCM with a 44-byte WAV header.
  if (file?.sizeBytes && /^voice-\d+\.wav$/.test(file.fileName)) return (file.sizeBytes - 44) / 48000
  return Number(props.label?.match(/^(\d+)\s*["”秒]$/)?.[1]) || 0
})
const time = (value: number) => `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2, '0')}`
const total = computed(() => length.value > 0 ? time(Math.max(1, Math.round(length.value))) : props.label || '语音')
const playTitle = computed(() => active.value ? '暂停语音' : '播放语音')

function syncTime() {
  if (!player.value) return
  const audio = player.value
  if (Number.isFinite(audio.duration)) duration.value = audio.duration
  else if (audio.seekable.length) duration.value = audio.seekable.end(audio.seekable.length - 1)
  elapsed.value = audio.ended ? 0 : audio.currentTime
}

function seek(event: Event) {
  if (player.value) player.value.currentTime = (event.target as HTMLInputElement).valueAsNumber
}

function changeRate() {
  rate.value = rate.value >= 2 ? 1 : rate.value + 0.5
  if (player.value) player.value.playbackRate = rate.value
}

async function activate(action: 'play' | 'download') {
  if (busy.value) return
  error.value = ''
  if (action === 'play' && active.value) {
    player.value?.pause()
    return
  }
  const intent = action === 'play' ? ++playIntent : 0
  if (!source.value && props.fetchVoice) {
    busy.value = true
    try {
      await props.fetchVoice(lifetime.signal)
      await nextTick()
    } catch (reason) {
      if (!lifetime.signal.aborted) error.value = reason instanceof Error ? reason.message : '取回失败，请重试'
      return
    } finally {
      busy.value = false
    }
  }
  if (lifetime.signal.aborted) return
  if (action === 'download') {
    downloadLink.value?.click()
    return
  }
  const audio = player.value
  if (!audio || intent !== playIntent) return
  if (playing && playing !== audio) playing.pause()
  playing = audio
  if (audio.error) audio.load()
  audio.playbackRate = rate.value
  try {
    await audio.play()
  } catch (reason) {
    if (lifetime.signal.aborted || intent !== playIntent) return
    error.value = reason instanceof Error && reason.name === 'NotAllowedError' ? '语音已就绪，请点播放' : '播放失败，可重试或下载'
  }
}

onBeforeUnmount(() => {
  lifetime.abort()
  player.value?.pause()
  if (playing === player.value) playing = undefined
  if (previewUrl) URL.revokeObjectURL(previewUrl)
})
</script>

<template>
  <div class="voice-message" data-block="media" data-media-kind="voice" :title="file?.fileName">
    <div v-if="!source && !fetchVoice" class="voice-unavailable">
      <AppIcon name="voice" :size="15" />{{ total }} · {{ unavailable || '原音未同步' }}
    </div>
    <div v-else class="voice-controls" :aria-busy="busy">
      <audio
        v-if="source" ref="player" :src="source" preload="none"
        @durationchange="syncTime" @timeupdate="syncTime" @ended="syncTime"
        @play="active = true" @pause="active = false"
        @error="error = '播放失败，可重试或下载'"
      />
      <button class="voice-play" type="button" :aria-label="playTitle" :title="playTitle" :disabled="busy" @click="activate('play')">
        <AppIcon v-if="busy" name="refresh" />
        <svg v-else viewBox="0 0 16 16" width="16" height="16" fill="currentColor" aria-hidden="true">
          <path :d="active ? 'M3 2h4v12H3zm6 0h4v12H9z' : 'M4 2a.7.7 0 0 1 1-.6l9 6a.7.7 0 0 1 0 1.2l-9 6a.7.7 0 0 1-1-.6Z'" />
        </svg>
      </button>
      <input v-if="source" type="range" aria-label="语音进度" :aria-valuetext="`${time(elapsed)} / ${total}`"
        min="0" :max="duration || 1" step="0.1" :value="elapsed" :disabled="!duration" @input="seek">
      <span class="voice-time" :title="total">{{ busy ? '正在取回…' : (active || elapsed) ? time(elapsed) : total }}</span>
      <button v-if="source" type="button" class="voice-rate" :aria-label="`播放速度 ${rate} 倍`" title="切换倍速" @click="changeRate">{{ rate }}×</button>
      <a v-if="source" ref="downloadLink" :href="previewUrl || source + '?download=1'" :download="file?.fileName" aria-label="下载语音" :title="`下载 ${file?.fileName}`">
        <AppIcon name="download" :size="17" />
      </a>
      <button v-else type="button" aria-label="下载语音" title="下载语音" :disabled="busy" @click="activate('download')">
        <AppIcon name="download" :size="17" />
      </button>
    </div>
    <small v-if="error" role="status">{{ error }}</small>
  </div>
</template>

<style scoped>
.voice-message { min-width: 0; max-width: 100%; font-size: 13px; }
.voice-controls, .voice-unavailable { display: flex; align-items: center; gap: 6px; }
.voice-unavailable { color: var(--text-secondary); }
.voice-controls button, .voice-controls a {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  min-height: 0;
  color: var(--accent-soft-text);
  box-shadow: none;
  border: 0;
  border-radius: 50%;
  background: transparent;
  cursor: pointer;
}
.voice-controls .voice-play { width: 31px; height: 31px; background: var(--accent-soft); color: var(--accent-soft-text); }
.voice-controls .voice-rate { width: 34px; border-radius: 8px; font-size: 12px; font-weight: 600; }
.voice-controls :is(button, a):hover { background: var(--quote-bg); color: var(--accent-soft-text); }
.voice-controls button:disabled { cursor: wait; }
.voice-controls input { min-width: 0; width: 98px; height: 26px; margin: 0; accent-color: var(--accent-base); cursor: pointer; }
.voice-controls input:disabled { cursor: default; }
.voice-time { min-width: 4ch; text-align: center; font-variant-numeric: tabular-nums; white-space: nowrap; }
.voice-message small { display: block; margin-top: 5px; color: var(--danger-text); }
</style>
