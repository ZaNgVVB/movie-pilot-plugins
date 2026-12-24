<script setup lang="ts">
import { computed, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    src?: string
    title?: string
    mediaType?: 'movie' | 'tv'
    preferProxy?: boolean
    width?: number
    height?: number
  }>(),
  {
    src: '',
    title: '',
    mediaType: 'movie',
    preferProxy: false,
    width: 48,
    height: 72,
  },
)

function buildMpImageProxyUrl(rawUrl: string): string {
  const clean = rawUrl.trim()
  if (!clean) return ''
  if (clean.startsWith('/api/v1/system/img/')) return clean
  return `/api/v1/system/img/1?imgurl=${encodeURIComponent(clean)}&cache=true`
}

const candidates = computed<string[]>(() => {
  const clean = (props.src || '').trim()
  if (!clean) return []
  if (clean.startsWith('/api/v1/system/img/')) {
    return [clean]
  }
  const proxied = buildMpImageProxyUrl(clean)
  if (props.preferProxy) {
    return proxied === clean ? [clean] : [proxied, clean]
  }
  return proxied === clean ? [clean] : [clean, proxied]
})

const attemptIndex = ref(0)
const loaded = ref(false)

watch(
  () => [props.src, props.preferProxy],
  () => {
    attemptIndex.value = 0
    loaded.value = false
  },
)

const activeSrc = computed(() => candidates.value[attemptIndex.value] || '')

const boxStyle = computed(() => ({
  width: `${props.width}px`,
  height: `${props.height}px`,
}))

const placeholderIcon = computed(() =>
  props.mediaType === 'tv' ? 'mdi-television-classic' : 'mdi-movie-open-outline',
)

const placeholderIconSize = computed(() => Math.max(20, Math.round(props.width * 0.42)))

function handleLoad() {
  loaded.value = true
}

function handleError() {
  loaded.value = false
  if (attemptIndex.value < candidates.value.length) {
    attemptIndex.value += 1
  }
}
</script>

<template>
  <div class="re0-poster-frame" :style="boxStyle">
    <img
      v-if="activeSrc"
      :key="activeSrc"
      :src="activeSrc"
      :alt="title ? `${title} 封面` : '影片封面'"
      class="re0-poster-img"
      :class="{ 're0-poster-img-ready': loaded }"
      loading="lazy"
      decoding="async"
      referrerpolicy="no-referrer"
      @load="handleLoad"
      @error="handleError"
    />
    <div v-if="!activeSrc || !loaded" class="re0-poster-placeholder" aria-hidden="true">
      <v-icon :icon="placeholderIcon" :size="placeholderIconSize" />
    </div>
  </div>
</template>

<style scoped>
.re0-poster-frame {
  position: relative;
  flex: 0 0 auto;
  overflow: hidden;
  border-radius: 6px;
  background-color: rgba(128, 128, 128, 0.14);
  border: 1px solid rgba(128, 128, 128, 0.16);
}

.re0-poster-img {
  position: relative;
  z-index: 1;
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  opacity: 0;
  transition: opacity 0.18s ease;
}

.re0-poster-img-ready {
  opacity: 1;
}

.re0-poster-placeholder {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  opacity: 0.45;
}
</style>
