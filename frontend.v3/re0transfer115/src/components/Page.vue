<script setup lang="ts">
import WorkspaceView from './WorkspaceView.vue'
import type { HostApiClient } from '../types/plugin'

const props = withDefaults(
  defineProps<{
    api?: HostApiClient
    pluginId?: string
    sourcePluginId?: string
  }>(),
  {
    pluginId: 'Re0Transfer115',
    sourcePluginId: '',
  },
)

const emit = defineEmits<{
  (e: 'action'): void
  (e: 'switch'): void
  (e: 'close'): void
}>()
</script>

<template>
  <div class="re0-page-wrap">
    <WorkspaceView
      :api="props.api"
      :plugin-id="props.pluginId"
      :source-plugin-id="props.sourcePluginId"
      :standalone="false"
      @action="emit('action')"
      @switch="emit('switch')"
      @close="emit('close')"
    />
  </div>
</template>

<style scoped>
.re0-page-wrap {
  padding: 4px;
}
</style>
