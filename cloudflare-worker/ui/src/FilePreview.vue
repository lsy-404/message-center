<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { appPath } from './base'

const props = defineProps<{ id: string, name: string, size: number | null }>()
const emit = defineEmits<{ expired: [] }>()
const kind = /\.(txt|md|csv|json|log|srt)$/i.test(props.name) ? 'text'
  : /\.(png|jpe?g|gif|webp)$/i.test(props.name) ? 'image'
    : /\.pdf$/i.test(props.name) ? 'pdf' : ''
const status = ref('正在打开…')
const text = ref('')
const objectUrl = ref('')
const controller = new AbortController()
const { signal } = controller
function imageType(bytes: Uint8Array) {
  if (bytes.length >= 8 && [137, 80, 78, 71, 13, 10, 26, 10].every((n, i) => bytes[i] === n)) return 'image/png'
  if (bytes.length >= 3 && bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255) return 'image/jpeg'
  const head = new TextDecoder('ascii').decode(bytes.slice(0, 12))
  if (head.startsWith('GIF87a') || head.startsWith('GIF89a')) return 'image/gif'
  if (head.startsWith('RIFF') && head.slice(8, 12) === 'WEBP') return 'image/webp'
  return ''
}
onMounted(async () => {
  if (!kind) { status.value = '此格式不支持预览，请下载后打开。'; return }
  if (kind === 'text' && (props.size ?? Infinity) > 1048576) { status.value = '文本超过 1 MiB 或大小未知，请下载后打开。'; return }
  try {
    const response = await fetch(appPath('/api/files/' + encodeURIComponent(props.id)), { cache: 'no-store', redirect: 'error', signal })
    if (response.status === 404 || response.status === 410) { if (!signal.aborted) emit('expired'); throw new Error('expired') }
    if (!response.ok) throw new Error('fetch')
    const blob = await response.blob()
    if (signal.aborted) return
    if (kind === 'text') {
      if (blob.size > 1048576) { status.value = '文本超过 1 MiB，请下载后打开。'; return }
      text.value = await blob.text()
      if (!signal.aborted) status.value = ''
      return
    }
    const head = new Uint8Array(await blob.slice(0, 12).arrayBuffer())
    if (signal.aborted) return
    const type = kind === 'pdf' && new TextDecoder('ascii').decode(head.slice(0, 5)) === '%PDF-'
      ? 'application/pdf' : kind === 'image' ? imageType(head) : ''
    if (!type) { status.value = '文件格式与扩展名不符，请下载后查看。'; return }
    objectUrl.value = URL.createObjectURL(blob.slice(0, blob.size, type))
    status.value = ''
  } catch (error) {
    if (!signal.aborted) status.value = error instanceof Error && error.message === 'expired' ? '文件已过期，请返回后重新取回。' : '无法预览，请下载后打开。'
  }
})
onUnmounted(() => { controller.abort(); if (objectUrl.value) URL.revokeObjectURL(objectUrl.value) })
</script>

<template>
  <div class="file-preview">
    <p v-if="status" role="status">{{ status }}</p>
    <pre v-else-if="kind === 'text'">{{ text }}</pre>
    <img v-else-if="kind === 'image' && objectUrl" :src="objectUrl" :alt="name" @error="status = '无法显示图片，请下载后打开。'">
    <div v-else-if="kind === 'pdf' && objectUrl">
      <p>PDF 将在新标签页打开。部分浏览器会直接下载文件。</p>
      <a :href="objectUrl" target="_blank" rel="noopener noreferrer">在新标签页查看 PDF</a>
    </div>
  </div>
</template>

<style scoped>
.file-preview { overflow: auto; min-height: 100px; padding: 0 18px 16px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; }
img { display: block; max-width: 100%; height: auto; margin: auto; }
a { color: var(--accent-soft-text); }
</style>
