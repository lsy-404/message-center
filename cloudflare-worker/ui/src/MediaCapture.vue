<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'

type Kind = 'audio' | 'video'

const props = defineProps<{ audio: boolean, video: boolean, disabled: boolean, maxBytes: number | null }>()
const emit = defineEmits<{ captured: [file: File], failed: [message: string] }>()

const supported = typeof navigator !== 'undefined' && Boolean(navigator.mediaDevices?.getUserMedia)
  && typeof MediaRecorder !== 'undefined'
const kind = ref<Kind | null>(null)
const stream = ref<MediaStream | null>(null)
const recording = ref(false)
const elapsed = ref(0)
const preview = ref<HTMLVideoElement | null>(null)
let recorder: MediaRecorder | null = null
let chunks: Blob[] = []
let bytes = 0
let startedAt = 0
let timer: number | undefined
let keep = false
let captureId = 0

const clock = computed(() => {
  const seconds = Math.floor(elapsed.value / 1000)
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
})

watch([preview, stream], ([element, media]) => {
  if (element && element.srcObject !== media) element.srcObject = media
})

function mimeFor(target: Kind) {
  const candidates = target === 'audio'
    ? ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm']
    : ['video/mp4', 'video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm']
  return candidates.find((type) => MediaRecorder.isTypeSupported(type)) || ''
}

function fileName(target: Kind, mime: string) {
  const stamp = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  const name = `${target === 'audio' ? '录音' : '录像'}-${stamp.getFullYear()}${pad(stamp.getMonth() + 1)}${pad(stamp.getDate())}`
    + `-${pad(stamp.getHours())}${pad(stamp.getMinutes())}${pad(stamp.getSeconds())}`
  const extension = mime.includes('mp4') ? (target === 'audio' ? 'm4a' : 'mp4') : 'webm'
  return `${name}.${extension}`
}

function release() {
  captureId++
  if (timer !== undefined) window.clearInterval(timer)
  timer = undefined
  for (const track of stream.value?.getTracks() ?? []) track.stop()
  stream.value = null
  recorder = null
  recording.value = false
  kind.value = null
  elapsed.value = 0
}

async function open(target: Kind) {
  if (kind.value || props.disabled) return
  kind.value = target
  const id = ++captureId
  try {
    const media = await navigator.mediaDevices.getUserMedia(target === 'audio'
      ? { audio: true }
      : { audio: true, video: { width: { ideal: 1280 }, height: { ideal: 720 } } })
    if (id !== captureId) {
      for (const track of media.getTracks()) track.stop()
      return
    }
    stream.value = media
    start()
  } catch (error) {
    if (id !== captureId) return
    release()
    const denied = error instanceof DOMException && (error.name === 'NotAllowedError' || error.name === 'SecurityError')
    emit('failed', denied ? `没有${target === 'audio' ? '麦克风' : '摄像头'}权限` : `无法打开${target === 'audio' ? '麦克风' : '摄像头'}`)
    return
  }
}

function start() {
  const media = stream.value
  const target = kind.value
  const id = captureId
  if (!media || !target) return
  const mimeType = mimeFor(target)
  // Bitrates keep a minute of recording well inside the device relay's 10 MB attachment limit.
  recorder = new MediaRecorder(media, {
    ...(mimeType ? { mimeType } : {}),
    audioBitsPerSecond: 64_000,
    ...(target === 'video' ? { videoBitsPerSecond: 1_000_000 } : {}),
  })
  chunks = []
  bytes = 0
  keep = false
  recorder.onerror = () => {
    if (id !== captureId) return
    keep = false
    emit('failed', '录制失败，请重试')
  }
  recorder.ondataavailable = (event) => {
    if (id !== captureId || !event.data.size) return
    chunks.push(event.data)
    bytes += event.data.size
    if (props.maxBytes && bytes > props.maxBytes * 0.95 && recorder?.state === 'recording') {
      emit('failed', '已到附件大小上限，录制已停止')
      finish(true)
    }
  }
  recorder.onstop = () => {
    if (id !== captureId) return
    const type = (recorder?.mimeType || mimeType || (target === 'audio' ? 'audio/webm' : 'video/webm')).split(';')[0]
    const blob = new Blob(chunks, { type })
    const name = fileName(target, type)
    const wanted = keep
    release()
    if (wanted && blob.size) emit('captured', new File([blob], name, { type }))
  }
  recorder.start(1000)
  startedAt = Date.now()
  recording.value = true
  timer = window.setInterval(() => { elapsed.value = Date.now() - startedAt }, 250)
}

function finish(save: boolean) {
  keep = save
  if (recorder && recorder.state !== 'inactive') recorder.stop()
  if (!save) release()
}

onUnmounted(() => finish(false))
</script>

<template>
  <div v-if="supported && (audio || video)" class="capture-picker">
    <button
      v-if="audio"
      type="button"
      class="quiet-button"
      title="录音"
      aria-label="录音"
      :disabled="disabled || Boolean(kind)"
      @click="open('audio')"
    >
      <AppIcon name="voice" :size="18" />
    </button>
    <button
      v-if="video"
      type="button"
      class="quiet-button"
      title="录像"
      aria-label="录像"
      :disabled="disabled || Boolean(kind)"
      @click="open('video')"
    >
      <AppIcon name="video" :size="18" />
    </button>
    <div v-if="kind" class="capture-panel" role="dialog" :aria-label="kind === 'audio' ? '录音' : '录像'">
      <video v-if="kind === 'video'" ref="preview" class="capture-preview" autoplay muted playsinline />
      <div class="capture-status">
        <span class="capture-dot" :class="{ live: recording }" aria-hidden="true" />
        <span>{{ recording ? `正在${kind === 'audio' ? '录音' : '录像'} ${clock}` : '正在请求权限…' }}</span>
      </div>
      <div class="capture-actions">
        <button type="button" class="quiet-button" @click="finish(false)">取消</button>
        <button type="button" class="capture-done" :disabled="!recording" @click="finish(true)">完成并添加</button>
      </div>
    </div>
  </div>
</template>
