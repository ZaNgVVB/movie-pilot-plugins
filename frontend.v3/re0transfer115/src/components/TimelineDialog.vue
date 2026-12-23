<script setup lang="ts">
import { computed } from 'vue'
import type { TaskStepItem, TransferTaskState } from '../types/plugin'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    task: TransferTaskState | null
    retrying?: boolean
  }>(),
  {
    retrying: false,
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'retry', taskId: string): void
}>()

const isOpen = computed({
  get: () => props.modelValue,
  set: (val: boolean) => emit('update:modelValue', val),
})

const isActive = computed(
  () => props.task?.status === 'queued' || props.task?.status === 'running',
)

const statusBadge = computed(() => {
  const status = props.task?.status
  if (status === 'queued') {
    const pos = props.task?.queue_position || 1
    return { color: 'info', text: `排队中 #${pos}` }
  }
  if (status === 'running') {
    return { color: 'primary', text: '执行中' }
  }
  if (status === 'success') {
    return { color: 'success', text: '已完成' }
  }
  if (status === 'failed') {
    return { color: 'error', text: '执行失败' }
  }
  return { color: 'secondary', text: '待确认' }
})

function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return ''
  if (ms < 1000) return `${Math.max(0, Math.round(ms))}ms`
  return `${(ms / 1000).toFixed(ms >= 10000 ? 1 : 2)}s`
}

function stepStatusColor(status: TaskStepItem['status']): string {
  if (status === 'success') return 'success'
  if (status === 'running') return 'primary'
  if (status === 'failed') return 'error'
  if (status === 'skipped') return 'secondary'
  return 'grey'
}

function stepStatusLabel(status: TaskStepItem['status']): string {
  if (status === 'success') return '完成'
  if (status === 'running') return '进行中'
  if (status === 'failed') return '失败'
  if (status === 'skipped') return '跳过'
  return '等待中'
}

function stepIcon(status: TaskStepItem['status']): string {
  if (status === 'success') return 'mdi-check-circle'
  if (status === 'failed') return 'mdi-close-circle'
  if (status === 'skipped') return 'mdi-skip-next-circle-outline'
  return 'mdi-circle-outline'
}
</script>

<template>
  <v-dialog v-model="isOpen" max-width="680">
    <v-card v-if="task">
      <v-card-title class="re0-tl-header">
        <div class="re0-tl-header-left">
          <span class="re0-tl-title">{{ task.title }}</span>
          <v-chip size="x-small" :color="statusBadge.color" variant="flat">
            <v-progress-circular
              v-if="isActive"
              indeterminate
              size="11"
              width="2"
              class="re0-tl-chip-spinner"
            />
            {{ statusBadge.text }}
          </v-chip>
        </div>
        <v-btn icon="mdi-close" variant="text" size="small" @click="isOpen = false" />
      </v-card-title>

      <v-divider />

      <v-card-text class="re0-tl-body">
        <!-- 任务概要元数据 -->
        <div class="re0-tl-meta-row">
          <v-chip v-if="task.target_dir" size="x-small" variant="tonal" prepend-icon="mdi-folder-outline">
            {{ task.target_dir }}
          </v-chip>
          <v-chip v-if="task.share_code" size="x-small" variant="tonal" prepend-icon="mdi-link-variant">
            {{ task.share_code }}
          </v-chip>
          <v-chip
            v-if="task.total_duration_ms !== null && task.total_duration_ms !== undefined"
            size="x-small"
            variant="outlined"
            prepend-icon="mdi-timer-outline"
          >
            总耗时 {{ formatDuration(task.total_duration_ms) }}
          </v-chip>
          <v-chip v-if="task.organized" size="x-small" color="success" variant="tonal">
            已触发整理
          </v-chip>
        </div>

        <!-- 汇总状态栏 -->
        <v-alert
          v-if="task.message"
          :type="task.status === 'failed' ? 'error' : task.status === 'success' ? 'success' : 'info'"
          variant="tonal"
          density="compact"
          class="re0-tl-alert"
        >
          {{ task.message }}
        </v-alert>

        <!-- 垂直执行步骤时间轴 -->
        <div class="re0-tl-list">
          <div
            v-for="(step, idx) in task.steps"
            :key="step.key"
            class="re0-tl-item"
            :class="`re0-tl-state-${step.status}`"
          >
            <div class="re0-tl-rail">
              <div class="re0-tl-dot">
                <v-progress-circular
                  v-if="step.status === 'running'"
                  indeterminate
                  size="18"
                  width="2"
                  color="primary"
                />
                <v-icon
                  v-else
                  :icon="stepIcon(step.status)"
                  :color="stepStatusColor(step.status)"
                  size="19"
                />
              </div>
              <div
                v-if="idx < task.steps.length - 1"
                class="re0-tl-line"
                :class="step.status === 'success' || step.status === 'skipped' ? 're0-tl-line-done' : ''"
              />
            </div>

            <div class="re0-tl-content">
              <div class="re0-tl-step-head">
                <span class="re0-tl-step-title">{{ step.title }}</span>
                <div class="re0-tl-step-badges">
                  <v-chip
                    size="x-small"
                    :color="stepStatusColor(step.status)"
                    :variant="step.status === 'running' || step.status === 'failed' ? 'flat' : 'tonal'"
                  >
                    {{ stepStatusLabel(step.status) }}
                  </v-chip>
                  <span v-if="step.duration_ms !== null && step.duration_ms !== undefined" class="re0-tl-time">
                    {{ formatDuration(step.duration_ms) }}
                  </span>
                  <span v-if="step.started_at" class="re0-tl-clock">
                    {{ step.started_at }}
                  </span>
                </div>
              </div>
              <div v-if="step.detail" class="re0-tl-step-detail">
                {{ step.detail }}
              </div>
            </div>
          </div>
        </div>

        <!-- 批量链接逐条结果明细 -->
        <div v-if="task.share_results && task.share_results.length > 1" class="re0-tl-batch-box">
          <div class="re0-tl-batch-title">逐条转存明细（{{ task.share_results.length }} 条）</div>
          <v-table density="compact">
            <thead>
              <tr>
                <th>分享码</th>
                <th>状态</th>
                <th>详情</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, rIdx) in task.share_results" :key="`${row.share_code}-${rIdx}`">
                <td><code>{{ row.share_code || '-' }}</code></td>
                <td>
                  <v-chip size="x-small" :color="row.success ? 'success' : 'error'" variant="flat">
                    {{ row.success ? '成功' : '失败' }}
                  </v-chip>
                </td>
                <td>{{ row.message }}</td>
              </tr>
            </tbody>
          </v-table>
        </div>
      </v-card-text>

      <v-divider />

      <v-card-actions class="re0-tl-actions">
        <span v-if="isActive" class="re0-tl-hint">关闭弹窗不会中断执行，可在页顶随时点回查看</span>
        <v-spacer />
        <v-btn
          v-if="task.status === 'failed' && task.can_retry && task.task_id"
          color="warning"
          variant="tonal"
          prepend-icon="mdi-restart"
          :loading="retrying"
          @click="emit('retry', task.task_id)"
        >
          重试任务
        </v-btn>
        <v-btn color="primary" variant="text" @click="isOpen = false">
          {{ isActive ? '后台继续' : '关闭' }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.re0-tl-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.re0-tl-header-left {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.re0-tl-title {
  font-size: 15px;
  font-weight: 600;
  word-break: break-word;
}

.re0-tl-chip-spinner {
  margin-right: 4px;
}

.re0-tl-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 70vh;
  overflow-y: auto;
}

.re0-tl-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.re0-tl-alert {
  margin-bottom: 2px;
}

.re0-tl-list {
  display: flex;
  flex-direction: column;
  padding: 4px 2px;
}

.re0-tl-item {
  display: flex;
  gap: 12px;
}

.re0-tl-rail {
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 22px;
  flex: 0 0 22px;
}

.re0-tl-dot {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 22px;
}

.re0-tl-line {
  width: 2px;
  flex: 1 1 auto;
  min-height: 18px;
  margin: 2px 0;
  background-color: rgba(128, 128, 128, 0.25);
}

.re0-tl-line-done {
  background-color: rgba(76, 175, 80, 0.55);
}

.re0-tl-content {
  flex: 1 1 auto;
  min-width: 0;
  padding-bottom: 14px;
}

.re0-tl-step-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.re0-tl-step-title {
  font-size: 14px;
  font-weight: 600;
}

.re0-tl-state-pending .re0-tl-step-title {
  opacity: 0.6;
}

.re0-tl-state-skipped .re0-tl-step-title {
  opacity: 0.72;
}

.re0-tl-step-badges {
  display: flex;
  align-items: center;
  gap: 8px;
}

.re0-tl-time,
.re0-tl-clock {
  font-size: 12px;
  opacity: 0.72;
  font-variant-numeric: tabular-nums;
}

.re0-tl-step-detail {
  margin-top: 4px;
  font-size: 12.5px;
  line-height: 1.45;
  opacity: 0.86;
  word-break: break-word;
}

.re0-tl-state-failed .re0-tl-step-detail {
  color: rgb(229, 57, 53);
  opacity: 1;
}

.re0-tl-batch-box {
  margin-top: 4px;
}

.re0-tl-batch-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 6px;
}

.re0-tl-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.re0-tl-hint {
  font-size: 12px;
  opacity: 0.72;
  padding-left: 8px;
}
</style>
