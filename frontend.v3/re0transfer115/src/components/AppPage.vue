<script setup lang="ts">
import WorkspaceView from './WorkspaceView.vue'
import type { HostApiClient } from '../types/plugin'

const props = withDefaults(
  defineProps<{
    api?: HostApiClient
    pluginId?: string
    sourcePluginId?: string
    navKey?: string
  }>(),
  {
    pluginId: 'Re0Transfer115',
    sourcePluginId: '',
    navKey: 'main',
  },
)

const emit = defineEmits<{
  (e: 'action'): void
}>()
</script>

<template>
  <div class="re0-app-page">
    <WorkspaceView
      :api="props.api"
      :plugin-id="props.pluginId"
      :source-plugin-id="props.sourcePluginId"
      :standalone="true"
      @action="emit('action')"
    />
  </div>
</template>

<style scoped>
.re0-app-page {
  padding: 16px;
}
</style>
