<script setup lang="ts">
import { computed, inject, onMounted, onUnmounted, ref } from 'vue'
import { createPluginApi, formatBytes } from '../api/client'
import MediaPoster from './MediaPoster.vue'
import TimelineDialog from './TimelineDialog.vue'
import type {
  BatchShareTransferResponse,
  ConfigProbeResponse,
  HistoryListResponse,
  HostApiClient,
  HostConfirm,
  HostToast,
  ParsedShareLink,
  PluginStatusData,
  Re0MediaItem,
  Re0ResourceItem,
  Re0ResourceListResponse,
  Re0SearchResponse,
  ShareFileNode,
  ShareLinkParseResponse,
  SharePreviewResponse,
  SubscribeSyncRunResponse,
  TaskListResponse,
  TransferHistoryRecord,
  TransferTaskState,
} from '../types/plugin'

const props = withDefaults(
  defineProps<{
    api?: HostApiClient
    pluginId?: string
    sourcePluginId?: string
    standalone?: boolean
  }>(),
  {
    pluginId: 'Re0Transfer115',
    sourcePluginId: '',
    standalone: false,
  },
)

const emit = defineEmits<{
  (e: 'action'): void
  (e: 'switch'): void
  (e: 'close'): void
}>()

const toast = inject<HostToast | null>('moviepilot:toast', null)
const hostConfirm = inject<HostConfirm | null>('moviepilot:confirm', null)
const pluginApi = computed(() => createPluginApi(props.api, props.pluginId))

const activeTab = ref<'re0' | 'share' | 'subscribe'>('re0')
const bannerMessage = ref('')
const bannerType = ref<'success' | 'info' | 'warning' | 'error'>('info')

// 插件整体状态
const statusLoading = ref(false)
const probing = ref(false)
const statusData = ref<PluginStatusData | null>(null)
const probeResult = ref<ConfigProbeResponse | null>(null)

// Tab 1: re0.me 搜索与资源转存
const searchQuery = ref('')
const searchType = ref('multi')
const searching = ref(false)
const searchWarning = ref('')
const preferImageProxy = ref(false)
const mediaResults = ref<Re0MediaItem[]>([])
const selectedMedia = ref<Re0MediaItem | null>(null)
const overviewExpanded = ref(false)
const resourcesLoading = ref(false)
const resourceList = ref<Re0ResourceItem[]>([])
const re0TargetDir = ref('')
const re0AutoOrganize = ref(false)
const transferringSlug = ref('')

// 付费积分二次确认弹窗（宿主 moviepilot:confirm 不存在时的兜底弹窗）
const paidConfirmDialog = ref(false)
const pendingPaidResource = ref<Re0ResourceItem | null>(null)

// Tab 2: 115 链接批量解析、预览选文件与转存
const shareInputText = ref('')
const shareManualCode = ref('')
const shareTargetDir = ref('')
const shareAutoOrganize = ref(false)
const parsingShares = ref(false)
const parsedShares = ref<ParsedShareLink[]>([])
const invalidShareLines = ref<string[]>([])
const transferringShares = ref(false)
const batchTransferResult = ref<BatchShareTransferResponse | null>(null)

// 文件树预览抽屉/弹窗
const previewDialog = ref(false)
const previewLoading = ref(false)
const previewLink = ref<ParsedShareLink | null>(null)
const previewData = ref<SharePreviewResponse | null>(null)
const previewBreadcrumbs = ref<Array<{ cid: number; name: string }>>([{ cid: 0, name: '分享根目录' }])
const selectedFileIds = ref<string[]>([])

// Tab 3: 订阅自动搜转与历史记录
const runningSync = ref(false)
const syncRunResult = ref<SubscribeSyncRunResponse | null>(null)
const historyLoading = ref(false)
const historyFilter = ref('')
const historyItems = ref<TransferHistoryRecord[]>([])
const historyTotal = ref(0)

// 实时时间轴任务状态与轮询管理
const timelineDialog = ref(false)
const activeTask = ref<TransferTaskState | null>(null)
const retryingTask = ref(false)
const taskRunningCount = ref(0)
const taskQueuedCount = ref(0)
const latestMemoryTask = ref<TransferTaskState | null>(null)
let taskPollTimer: ReturnType<typeof setInterval> | null = null

const headerTaskChip = computed(() => {
  if (taskRunningCount.value > 0 || taskQueuedCount.value > 0) {
    const parts: string[] = []
    if (taskRunningCount.value > 0) parts.push(`执行中 ${taskRunningCount.value}`)
    if (taskQueuedCount.value > 0) parts.push(`排队 ${taskQueuedCount.value}`)
    return {
      color: 'primary',
      active: true,
      label: `任务：${parts.join(' / ')}`,
    }
  }
  const latest = latestMemoryTask.value
  if (!latest) return null
  if (latest.status === 'success') {
    return { color: 'success', active: false, label: '最近任务：已完成' }
  }
  if (latest.status === 'failed') {
    return { color: 'error', active: false, label: '最近任务：失败' }
  }
  return null
})

const searchTypeOptions = [
  { title: '全部（影/剧）', value: 'multi' },
  { title: '电影', value: 'movie' },
  { title: '剧集', value: 'tv' },
  { title: '电影 TMDB ID', value: 'movie_tmdb_id' },
  { title: '剧集 TMDB ID', value: 'tv_tmdb_id' },
]

const historyFilterOptions = [
  { title: '全部来源', value: '' },
  { title: 'Re0 手动转存', value: 're0_manual' },
  { title: 'MP 订阅自动搜转', value: 're0_subscribe' },
  { title: '115 链接转存', value: 'share_link' },
]

function notify(type: 'success' | 'info' | 'warning' | 'error', msg: string) {
  bannerType.value = type
  bannerMessage.value = msg
  if (toast) {
    toast[type](msg)
  }
}

async function confirmAction(title: string, content: string): Promise<boolean> {
  if (hostConfirm) {
    const confirmed = await hostConfirm({
      type: 'warn',
      title,
      content,
      confirmText: '确认继续',
      cancelText: '取消',
    })
    return Boolean(confirmed)
  }
  return window.confirm(`${title}\n\n${content}`)
}

async function loadStatus() {
  statusLoading.value = true
  try {
    const res = await pluginApi.value.get<PluginStatusData>('status')
    if (res.success && res.data) {
      statusData.value = res.data
      const defaultDir = res.data.default_target_dir || res.data.preset_dirs?.[0]?.path || '/我的接收/Re0转存'
      if (!re0TargetDir.value) {
        re0TargetDir.value = defaultDir
      }
      if (!shareTargetDir.value) {
        shareTargetDir.value = defaultDir
      }
      re0AutoOrganize.value = res.data.auto_organize
      shareAutoOrganize.value = res.data.auto_organize
    } else if (res.message) {
      notify('warning', res.message)
    }
  } catch (err) {
    notify('error', `获取插件状态失败：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    statusLoading.value = false
  }
}

async function probeConnections() {
  probing.value = true
  try {
    const res = await pluginApi.value.post<ConfigProbeResponse>('probe')
    if (res.success && res.data) {
      probeResult.value = res.data
      const p115Ok = Boolean(res.data.p115?.ok)
      const re0Ok = Boolean(res.data.re0?.ok)
      notify(
        p115Ok && re0Ok ? 'success' : 'warning',
        `115：${String(res.data.p115?.message || '')} ｜ re0.me：${String(res.data.re0?.message || '')}`,
      )
      await loadStatus()
    } else {
      notify('error', res.message || '连通性检测失败')
    }
  } catch (err) {
    notify('error', `连通性检测异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    probing.value = false
  }
}

async function resetRe0Circuit() {
  try {
    const res = await pluginApi.value.post<PluginStatusData>('re0/reset_circuit')
    if (res.success && res.data) {
      statusData.value = res.data
      notify('success', res.message || '已解除 re0.me 风控熔断')
    }
  } catch (err) {
    notify('error', `重置熔断失败：${err instanceof Error ? err.message : String(err)}`)
  }
}

function mergeMediaMetadata(base: Re0MediaItem, incoming: Re0MediaItem): Re0MediaItem {
  const isPlaceholderTitle =
    !base.title || base.title.trim().startsWith('TMDB ')
  return {
    ...base,
    title: isPlaceholderTitle && incoming.title ? incoming.title : base.title || incoming.title,
    original_title: base.original_title || incoming.original_title,
    year: base.year || incoming.year,
    poster: base.poster || incoming.poster,
    overview: base.overview || incoming.overview,
  }
}

async function runRe0Search() {
  const q = searchQuery.value.trim()
  if (!q) {
    notify('warning', '请输入影视关键词或 TMDB ID（支持如 438631 或 tv:1399）')
    return
  }
  searching.value = true
  searchWarning.value = ''
  selectedMedia.value = null
  overviewExpanded.value = false
  resourceList.value = []
  try {
    const res = await pluginApi.value.get<Re0SearchResponse>('re0/search', {
      query: q,
      search_type: searchType.value,
      page: 1,
    })
    if (!res.success || !res.data) {
      notify('error', res.message || '搜索失败')
      return
    }
    preferImageProxy.value = Boolean(res.data.prefer_image_proxy)
    mediaResults.value = res.data.items
    searchWarning.value = res.data.warning || ''
    if (res.data.items.length === 0) {
      notify('info', '未找到匹配影视，可尝试直接输入 TMDB ID（例如 movie:438631）')
    } else if (res.data.items.length === 1) {
      await selectMediaItem(res.data.items[0])
    }
  } catch (err) {
    notify('error', `re0.me 搜索异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    searching.value = false
  }
}

async function selectMediaItem(item: Re0MediaItem) {
  const targetKey = `${item.media_type}:${item.tmdb_id}`
  selectedMedia.value = item
  overviewExpanded.value = false
  resourcesLoading.value = true
  resourceList.value = []
  try {
    const res = await pluginApi.value.get<Re0ResourceListResponse>('re0/resources', {
      media_type: item.media_type,
      tmdb_id: item.tmdb_id,
    })
    if (!res.success || !res.data) {
      notify('error', res.message || '加载 115 资源列表失败')
      return
    }
    if (res.data.prefer_image_proxy !== undefined) {
      preferImageProxy.value = Boolean(res.data.prefer_image_proxy)
    }
    if (res.data.media) {
      const incoming = res.data.media
      const idx = mediaResults.value.findIndex(
        m => `${m.media_type}:${m.tmdb_id}` === targetKey,
      )
      if (idx >= 0) {
        const merged = mergeMediaMetadata(mediaResults.value[idx], incoming)
        mediaResults.value.splice(idx, 1, merged)
        if (
          selectedMedia.value &&
          `${selectedMedia.value.media_type}:${selectedMedia.value.tmdb_id}` === targetKey
        ) {
          selectedMedia.value = merged
        }
      } else if (
        selectedMedia.value &&
        `${selectedMedia.value.media_type}:${selectedMedia.value.tmdb_id}` === targetKey
      ) {
        selectedMedia.value = mergeMediaMetadata(selectedMedia.value, incoming)
      }
    }
    if (
      !selectedMedia.value ||
      `${selectedMedia.value.media_type}:${selectedMedia.value.tmdb_id}` !== targetKey
    ) {
      return
    }
    resourceList.value = res.data.resources
    if (res.data.resources.length === 0) {
      notify('info', `${selectedMedia.value.title} 在 re0.me 暂无可用 115 资源`)
    }
  } catch (err) {
    notify('error', `拉取 115 资源列表异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    if (
      selectedMedia.value &&
      `${selectedMedia.value.media_type}:${selectedMedia.value.tmdb_id}` === targetKey
    ) {
      resourcesLoading.value = false
    }
  }
}

function stopTaskPolling() {
  if (taskPollTimer !== null) {
    clearInterval(taskPollTimer)
    taskPollTimer = null
  }
}

async function refreshTaskList() {
  try {
    const res = await pluginApi.value.get<TaskListResponse>('tasks', { limit: 10 })
    if (res.success && res.data) {
      taskRunningCount.value = res.data.running_count
      taskQueuedCount.value = res.data.queued_count
      if (res.data.items.length > 0) {
        const runningItem =
          res.data.items.find(t => t.status === 'running') ||
          res.data.items.find(t => t.status === 'queued') ||
          res.data.items[0]
        latestMemoryTask.value = runningItem
      }
      if (res.data.running_count === 0 && res.data.queued_count === 0) {
        const cur = activeTask.value
        if (!cur || (cur.status !== 'queued' && cur.status !== 'running')) {
          stopTaskPolling()
        }
      }
    }
  } catch {
    // 忽略次要轮询异常
  }
}

function applyFinishedTaskEffects(task: TransferTaskState) {
  if (task.task_type === 're0_transfer' && task.status === 'success' && task.slug) {
    const hit = resourceList.value.find(item => item.slug === task.slug)
    if (hit) {
      hit.already_transferred = true
    }
  }
  if (task.task_type === 'share_transfer' && task.share_results.length > 0) {
    const succeeded = task.share_results.filter(r => r.success).length
    batchTransferResult.value = {
      total: task.share_results.length,
      succeeded,
      failed: task.share_results.length - succeeded,
      results: task.share_results,
    }
  }
  if (task.status === 'success') {
    notify('success', task.message || `任务已完成：${task.title}`)
    emit('action')
  } else if (task.status === 'failed') {
    notify('error', task.message || `任务执行失败：${task.title}`)
  }
  loadHistory()
  loadStatus()
}

function startTaskPolling(taskId: string) {
  stopTaskPolling()
  const poll = async () => {
    try {
      const [detailRes] = await Promise.all([
        pluginApi.value.get<TransferTaskState>(`tasks/${taskId}`),
        refreshTaskList(),
      ])
      if (detailRes.success && detailRes.data) {
        const prevStatus = activeTask.value?.status
        activeTask.value = detailRes.data
        latestMemoryTask.value = detailRes.data
        const finished = detailRes.data.status === 'success' || detailRes.data.status === 'failed'
        if (finished) {
          if (prevStatus === 'queued' || prevStatus === 'running') {
            applyFinishedTaskEffects(detailRes.data)
          }
          if (taskRunningCount.value === 0 && taskQueuedCount.value === 0) {
            stopTaskPolling()
          }
        }
      }
    } catch {
      // 保留下一轮重试，避免网络抖动中断监控
    }
  }
  taskPollTimer = setInterval(poll, 800)
}

function openTaskTimeline(task: TransferTaskState) {
  activeTask.value = task
  timelineDialog.value = true
  if (task.task_id && (task.status === 'queued' || task.status === 'running')) {
    startTaskPolling(task.task_id)
  }
}

function openLatestTaskDialog() {
  const target = activeTask.value || latestMemoryTask.value
  if (!target) return
  openTaskTimeline(target)
}

function openHistoryTimeline(rec: TransferHistoryRecord) {
  activeTask.value = {
    task_id: rec.task_id || rec.id,
    task_type: rec.source === 'share_link' ? 'share_transfer' : 're0_transfer',
    title: rec.title,
    status: rec.status === 'failed' ? 'failed' : 'success',
    queue_position: 0,
    created_at: rec.created_at,
    started_at: rec.created_at,
    finished_at: rec.created_at,
    total_duration_ms: rec.total_duration_ms ?? null,
    target_dir: rec.target_dir,
    share_code: rec.share_code,
    slug: rec.slug,
    unlock_points: rec.unlock_points,
    requires_confirmation: false,
    organized: rec.organized,
    can_retry: false,
    message: rec.message,
    steps: rec.steps || [],
    share_results: [],
  }
  timelineDialog.value = true
}

async function handleRetryTask(taskId: string) {
  retryingTask.value = true
  try {
    const res = await pluginApi.value.post<TransferTaskState>(`tasks/${taskId}/retry`)
    if (res.success && res.data) {
      latestMemoryTask.value = res.data
      openTaskTimeline(res.data)
      await refreshTaskList()
    } else {
      notify('error', res.message || '重试任务失败')
    }
  } catch (err) {
    notify('error', `重试任务异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    retryingTask.value = false
  }
}

async function requestRe0Transfer(resource: Re0ResourceItem, confirmedPaid = false) {
  if (resource.unlock_points > 0 && !confirmedPaid) {
    if (hostConfirm) {
      const ok = await confirmAction(
        `确认消耗 ${resource.unlock_points} 积分解锁并转存？`,
        `资源：${resource.title}\n目标目录：${re0TargetDir.value || '默认接收目录'}\n\n确认后将向 re0.me 提交解锁请求并转存至你的 115 网盘。`,
      )
      if (!ok) return
      await requestRe0Transfer(resource, true)
      return
    }
    pendingPaidResource.value = resource
    paidConfirmDialog.value = true
    return
  }

  transferringSlug.value = resource.slug
  try {
    const res = await pluginApi.value.post<TransferTaskState>('re0/transfer/async', {
      slug: resource.slug,
      title: selectedMedia.value
        ? `${selectedMedia.value.title} - ${resource.title}`
        : resource.title,
      media_type: selectedMedia.value?.media_type || 'default',
      tmdb_id: selectedMedia.value?.tmdb_id || '',
      unlock_points: resource.unlock_points,
      confirm_paid: confirmedPaid,
      target_dir: re0TargetDir.value || undefined,
      category: selectedMedia.value?.media_type || undefined,
      auto_organize: re0AutoOrganize.value,
    })

    if (res.data?.requires_confirmation) {
      pendingPaidResource.value = resource
      paidConfirmDialog.value = true
      return
    }

    if (res.success && res.data && res.data.task_id) {
      latestMemoryTask.value = res.data
      openTaskTimeline(res.data)
      await refreshTaskList()
    } else {
      notify('error', res.message || res.data?.message || '提交解锁转存任务失败')
    }
  } catch (err) {
    notify('error', `转存请求异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    transferringSlug.value = ''
  }
}

async function confirmPaidFallback() {
  const item = pendingPaidResource.value
  paidConfirmDialog.value = false
  pendingPaidResource.value = null
  if (item) {
    await requestRe0Transfer(item, true)
  }
}

async function parseShareInput() {
  const text = shareInputText.value.trim()
  if (!text) {
    notify('warning', '请先粘贴包含 115 分享链接的文本')
    return
  }
  parsingShares.value = true
  batchTransferResult.value = null
  try {
    const res = await pluginApi.value.post<ShareLinkParseResponse>('share/parse', { text })
    if (res.success && res.data) {
      parsedShares.value = res.data.items.map(item => ({
        ...item,
        receive_code: item.receive_code || (res.data!.items.length === 1 ? shareManualCode.value.trim() : ''),
      }))
      invalidShareLines.value = res.data.invalid_lines
      if (parsedShares.value.length === 0) {
        notify('warning', '未识别到有效的 115 分享链接（支持 115.com / 115cdn.com / anxia.com）')
      } else {
        notify('success', `成功识别 ${parsedShares.value.length} 条 115 分享链接`)
      }
    } else {
      notify('error', res.message || '解析链接失败')
    }
  } catch (err) {
    notify('error', `解析链接异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    parsingShares.value = false
  }
}

async function openSharePreview(link: ParsedShareLink, cid = 0, folderName?: string) {
  previewLink.value = link
  previewDialog.value = true
  previewLoading.value = true
  selectedFileIds.value = []
  if (cid === 0) {
    previewBreadcrumbs.value = [{ cid: 0, name: '分享根目录' }]
  } else if (folderName) {
    const existsIdx = previewBreadcrumbs.value.findIndex(b => b.cid === cid)
    if (existsIdx >= 0) {
      previewBreadcrumbs.value = previewBreadcrumbs.value.slice(0, existsIdx + 1)
    } else {
      previewBreadcrumbs.value.push({ cid, name: folderName })
    }
  }
  try {
    const res = await pluginApi.value.post<SharePreviewResponse>('share/preview', {
      url: link.normalized_url,
      receive_code: link.receive_code || shareManualCode.value.trim(),
      cid,
      limit: 200,
      offset: 0,
    })
    if (res.success && res.data) {
      previewData.value = res.data
    } else {
      previewData.value = null
      notify('error', res.message || '获取 115 分享目录树失败')
    }
  } catch (err) {
    previewData.value = null
    notify('error', `预览分享内容异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    previewLoading.value = false
  }
}

function togglePreviewSelectAll() {
  const allIds = (previewData.value?.items || []).map(node => node.file_id)
  if (selectedFileIds.value.length === allIds.length) {
    selectedFileIds.value = []
  } else {
    selectedFileIds.value = allIds
  }
}

async function transferSelectedPreviewFiles() {
  if (!previewLink.value) return
  if (selectedFileIds.value.length === 0) {
    notify('warning', '请至少勾选一个文件或文件夹，或直接点击整包转存')
    return
  }
  transferringShares.value = true
  try {
    const res = await pluginApi.value.post<TransferTaskState>('share/transfer/async', {
      url: previewLink.value.normalized_url,
      receive_code: previewLink.value.receive_code || shareManualCode.value.trim(),
      file_ids: selectedFileIds.value,
      target_dir: shareTargetDir.value || undefined,
      auto_organize: shareAutoOrganize.value,
    })
    if (res.success && res.data && res.data.task_id) {
      previewDialog.value = false
      latestMemoryTask.value = res.data
      openTaskTimeline(res.data)
      await refreshTaskList()
    } else {
      notify('error', res.message || '提交选文件转存任务失败')
    }
  } catch (err) {
    notify('error', `选文件转存异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    transferringShares.value = false
  }
}

async function runBatchShareTransfer() {
  const text = shareInputText.value.trim()
  if (!text) {
    notify('warning', '请先粘贴 115 分享链接或包含链接的文案')
    return
  }
  transferringShares.value = true
  batchTransferResult.value = null
  try {
    const payload =
      parsedShares.value.length === 1
        ? {
            url: parsedShares.value[0].normalized_url,
            receive_code: parsedShares.value[0].receive_code || shareManualCode.value.trim(),
            target_dir: shareTargetDir.value || undefined,
            auto_organize: shareAutoOrganize.value,
          }
        : {
            text,
            receive_code: shareManualCode.value.trim(),
            target_dir: shareTargetDir.value || undefined,
            auto_organize: shareAutoOrganize.value,
          }
    const res = await pluginApi.value.post<TransferTaskState>('share/transfer/async', payload)
    if (res.success && res.data && res.data.task_id) {
      latestMemoryTask.value = res.data
      openTaskTimeline(res.data)
      await refreshTaskList()
    } else {
      notify('warning', res.message || '提交转存任务失败')
    }
  } catch (err) {
    notify('error', `批量转存异常：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    transferringShares.value = false
  }
}

async function triggerSubscribeSync() {
  runningSync.value = true
  syncRunResult.value = null
  try {
    const res = await pluginApi.value.post<SubscribeSyncRunResponse>('subscribe/run')
    if (res.data) {
      syncRunResult.value = res.data
    }
    notify(res.success ? 'success' : 'warning', res.message || '订阅巡检已结束')
    await loadStatus()
    await loadHistory()
  } catch (err) {
    notify('error', `执行订阅巡检失败：${err instanceof Error ? err.message : String(err)}`)
  } finally {
    runningSync.value = false
  }
}

async function loadHistory() {
  historyLoading.value = true
  try {
    const res = await pluginApi.value.get<HistoryListResponse>('history', {
      limit: 100,
      source: historyFilter.value || undefined,
    })
    if (res.success && res.data) {
      historyItems.value = res.data.items
      historyTotal.value = res.data.total
    }
  } catch {
    // 忽略次要拉取异常，保留主页面可用
  } finally {
    historyLoading.value = false
  }
}

async function clearRecords(clearHistory: boolean, clearDedup: boolean) {
  const label = clearDedup ? '清空历史与订阅去重缓存（可能导致历史订阅被重新评估）' : '清空历史记录列表'
  const ok = await confirmAction('确认清理记录', `即将执行：${label}，是否继续？`)
  if (!ok) return
  try {
    const res = await pluginApi.value.post('history/clear', {
      clear_history: clearHistory,
      clear_dedup: clearDedup,
    })
    if (res.success) {
      notify('success', res.message || '清理完成')
      await loadStatus()
      await loadHistory()
    }
  } catch (err) {
    notify('error', `清理失败：${err instanceof Error ? err.message : String(err)}`)
  }
}

function sourceLabel(src: TransferHistoryRecord['source']): string {
  if (src === 're0_manual') return 'Re0 搜索'
  if (src === 're0_subscribe') return 'MP 订阅'
  return '115 链接'
}

function enterFolder(node: ShareFileNode) {
  if (!node.is_dir || !previewLink.value) return
  const nextCid = Number(node.cid || node.file_id)
  if (!Number.isNaN(nextCid)) {
    openSharePreview(previewLink.value, nextCid, node.name)
  }
}

onMounted(async () => {
  await Promise.all([loadStatus(), loadHistory(), refreshTaskList()])
  if (
    latestMemoryTask.value &&
    (latestMemoryTask.value.status === 'queued' || latestMemoryTask.value.status === 'running')
  ) {
    startTaskPolling(latestMemoryTask.value.task_id)
  }
})

onUnmounted(() => {
  stopTaskPolling()
})
</script>

<template>
  <div class="re0-plugin-root">
    <!-- 顶部凭据与运行状态条 -->
    <v-card variant="tonal" class="re0-header-card">
      <v-card-text class="re0-header-body">
        <div class="re0-header-left">
          <div class="re0-title-row">
            <span class="re0-title-text">Re0 115 转存助手</span>
            <v-chip
              size="small"
              :color="statusData?.credentials.p115_ready ? 'success' : 'warning'"
              variant="flat"
            >
              115：{{ statusData?.credentials.p115_source_label || '检测中...' }}
            </v-chip>
            <v-chip
              size="small"
              :color="statusData?.credentials.re0_cookie_configured ? 'primary' : 'warning'"
              variant="flat"
            >
              re0.me Cookie：{{ statusData?.credentials.re0_cookie_configured ? '已配置' : '待填写' }}
            </v-chip>
            <v-chip
              v-if="statusData?.auto_subscribe_enabled"
              size="small"
              color="info"
              variant="tonal"
            >
              自动订阅已开启（上限 {{ statusData.auto_max_points }} 积分）
            </v-chip>
            <v-chip
              v-if="headerTaskChip"
              size="small"
              :color="headerTaskChip.color"
              variant="flat"
              class="re0-clickable-chip"
              @click="openLatestTaskDialog"
            >
              <v-progress-circular
                v-if="headerTaskChip.active"
                indeterminate
                size="11"
                width="2"
                class="re0-inline-spinner"
              />
              {{ headerTaskChip.label }}（点此查看时间轴）
            </v-chip>
          </div>
        </div>

        <div class="re0-header-actions">
          <v-btn
            size="small"
            variant="tonal"
            color="primary"
            :loading="probing"
            prepend-icon="mdi-lan-check"
            @click="probeConnections"
          >
            检测连通性
          </v-btn>
          <v-btn
            size="small"
            variant="text"
            :loading="statusLoading"
            prepend-icon="mdi-refresh"
            @click="loadStatus"
          >
            刷新
          </v-btn>
          <v-btn
            v-if="!standalone"
            size="small"
            variant="tonal"
            prepend-icon="mdi-cog"
            @click="emit('switch')"
          >
            设置
          </v-btn>
        </div>
      </v-card-text>
    </v-card>

    <!-- 风控熔断告警 -->
    <v-alert
      v-if="statusData?.credentials.re0_circuit_open"
      type="error"
      variant="tonal"
      class="re0-section-gap"
    >
      <div class="re0-alert-flex">
        <span>{{ statusData.credentials.re0_circuit_reason }}</span>
        <v-btn size="small" color="error" variant="flat" @click="resetRe0Circuit">
          已更新 Cookie，解除熔断
        </v-btn>
      </div>
    </v-alert>

    <!-- 内联反馈提示（宿主页无 Toast 或需留痕时可见） -->
    <v-alert
      v-if="bannerMessage"
      :type="bannerType"
      variant="tonal"
      closable
      density="compact"
      class="re0-section-gap"
      @click:close="bannerMessage = ''"
    >
      {{ bannerMessage }}
    </v-alert>

    <!-- 主功能标签页 -->
    <v-card variant="outlined" class="re0-section-gap">
      <v-tabs v-model="activeTab" color="primary" density="comfortable">
        <v-tab value="re0" prepend-icon="mdi-movie-search">Re0 搜索转存</v-tab>
        <v-tab value="share" prepend-icon="mdi-link-variant">115 链接转存</v-tab>
        <v-tab value="subscribe" prepend-icon="mdi-history">
          订阅搜转与历史 ({{ historyTotal }})
        </v-tab>
      </v-tabs>

      <v-divider />

      <v-card-text class="re0-tab-body">
        <!-- Tab 1: re0.me 搜索与资源转存 -->
        <div v-if="activeTab === 're0'">
          <div class="re0-search-bar">
            <v-text-field
              v-model="searchQuery"
              label="搜索影视名称或直接输入 TMDB ID（如 沙丘 / 438631 / tv:1399）"
              density="compact"
              variant="outlined"
              hide-details
              clearable
              class="re0-grow-input"
              @keyup.enter="runRe0Search"
            />
            <v-select
              v-model="searchType"
              :items="searchTypeOptions"
              label="类型"
              density="compact"
              variant="outlined"
              hide-details
              class="re0-type-select"
            />
            <v-btn
              color="primary"
              :loading="searching"
              prepend-icon="mdi-magnify"
              @click="runRe0Search"
            >
              搜索
            </v-btn>
          </div>

          <div class="re0-dir-bar">
            <v-text-field
              v-model="re0TargetDir"
              label="115 转存目标目录（默认使用设置的接收目录，可临时修改）"
              density="compact"
              variant="outlined"
              hide-details
              class="re0-grow-input"
            />
            <v-switch
              v-model="re0AutoOrganize"
              label="转存后触发 MP 整理"
              color="primary"
              density="compact"
              hide-details
            />
          </div>

          <v-alert
            v-if="searchWarning"
            type="info"
            variant="tonal"
            density="compact"
            class="re0-section-gap"
          >
            {{ searchWarning }}
          </v-alert>

          <div class="re0-split-grid">
            <!-- 左侧：影视搜索结果 -->
            <div class="re0-media-column">
              <div class="re0-sub-heading">影视条目（{{ mediaResults.length }}）</div>
              <div v-if="mediaResults.length === 0" class="re0-empty-hint">
                输入关键词或 TMDB ID 开始检索；选中条目后将只读拉取 re0.me 115 资源列表（不会自动消耗积分）。
              </div>
              <div v-else class="re0-media-list">
                <v-card
                  v-for="item in mediaResults"
                  :key="`${item.media_type}:${item.tmdb_id}`"
                  :variant="
                    selectedMedia?.tmdb_id === item.tmdb_id &&
                    selectedMedia?.media_type === item.media_type
                      ? 'tonal'
                      : 'outlined'
                  "
                  :color="
                    selectedMedia?.tmdb_id === item.tmdb_id &&
                    selectedMedia?.media_type === item.media_type
                      ? 'primary'
                      : undefined
                  "
                  class="re0-media-card"
                  @click="selectMediaItem(item)"
                >
                  <v-card-text class="re0-media-card-body">
                    <MediaPoster
                      :src="item.poster"
                      :title="item.title"
                      :media-type="item.media_type"
                      :prefer-proxy="preferImageProxy"
                      :width="48"
                      :height="72"
                    />
                    <div class="re0-media-content">
                      <div class="re0-media-title" :title="item.title">{{ item.title }}</div>
                      <div class="re0-media-meta">
                        <v-chip size="x-small" label>
                          {{ item.media_type === 'tv' ? '剧集' : '电影' }}
                        </v-chip>
                        <span v-if="item.year">{{ item.year }}</span>
                        <span>TMDB #{{ item.tmdb_id }}</span>
                      </div>
                    </div>
                  </v-card-text>
                </v-card>
              </div>
            </div>

            <!-- 右侧：115 资源列表 -->
            <div class="re0-resource-column">
              <div class="re0-sub-heading">
                <span>
                  115 资源列表
                  <template v-if="selectedMedia"> · {{ selectedMedia.title }}</template>
                </span>
                <v-progress-circular
                  v-if="resourcesLoading"
                  indeterminate
                  size="18"
                  width="2"
                  color="primary"
                />
              </div>

              <!-- 选中影片封面信息横幅（纯展示 + 可折叠简介） -->
              <v-card
                v-if="selectedMedia"
                variant="tonal"
                class="re0-selected-banner"
              >
                <v-card-text class="re0-selected-banner-body">
                  <MediaPoster
                    :src="selectedMedia.poster"
                    :title="selectedMedia.title"
                    :media-type="selectedMedia.media_type"
                    :prefer-proxy="preferImageProxy"
                    :width="76"
                    :height="114"
                  />
                  <div class="re0-selected-info">
                    <div class="re0-selected-title-row">
                      <span class="re0-selected-title">{{ selectedMedia.title }}</span>
                      <span
                        v-if="
                          selectedMedia.original_title &&
                          selectedMedia.original_title !== selectedMedia.title
                        "
                        class="re0-selected-original"
                      >
                        {{ selectedMedia.original_title }}
                      </span>
                    </div>
                    <div class="re0-selected-meta">
                      <v-chip size="x-small" label color="primary" variant="tonal">
                        {{ selectedMedia.media_type === 'tv' ? '剧集' : '电影' }}
                      </v-chip>
                      <v-chip v-if="selectedMedia.year" size="x-small" label variant="tonal">
                        {{ selectedMedia.year }}
                      </v-chip>
                      <v-chip size="x-small" label variant="outlined">
                        TMDB #{{ selectedMedia.tmdb_id }}
                      </v-chip>
                      <v-chip
                        v-if="!resourcesLoading"
                        size="x-small"
                        label
                        :color="resourceList.length > 0 ? 'success' : 'secondary'"
                        variant="tonal"
                      >
                        {{ resourceList.length }} 条 115 资源
                      </v-chip>
                    </div>
                    <div v-if="selectedMedia.overview" class="re0-selected-overview-wrap">
                      <div
                        class="re0-selected-overview"
                        :class="{ 're0-selected-overview-clamped': !overviewExpanded }"
                      >
                        {{ selectedMedia.overview }}
                      </div>
                      <v-btn
                        v-if="selectedMedia.overview.length > 90"
                        size="x-small"
                        variant="text"
                        color="primary"
                        class="re0-overview-toggle"
                        @click="overviewExpanded = !overviewExpanded"
                      >
                        {{ overviewExpanded ? '收起简介' : '展开简介' }}
                      </v-btn>
                    </div>
                  </div>
                </v-card-text>
              </v-card>

              <div v-if="!selectedMedia" class="re0-empty-hint">
                请在左侧选择一部影视查看其 re0.me 115 网盘资源。
              </div>
              <div v-else-if="!resourcesLoading && resourceList.length === 0" class="re0-empty-hint">
                当前条目在 re0.me 暂未发现 115 网盘资源，或 re0.me Cookie 尚未配置。
              </div>
              <div v-else class="re0-resource-list">
                <v-card
                  v-for="res in resourceList"
                  :key="res.slug"
                  variant="outlined"
                  class="re0-resource-card"
                >
                  <v-card-text class="re0-resource-card-body">
                    <div class="re0-resource-info">
                      <div class="re0-resource-title">{{ res.title }}</div>
                      <div class="re0-chip-row">
                        <v-chip
                          size="x-small"
                          :color="res.is_unlocked || res.unlock_points === 0 ? 'success' : 'warning'"
                          variant="flat"
                        >
                          {{ res.is_unlocked ? '已解锁' : res.unlock_points === 0 ? '免费' : `需 ${res.unlock_points} 积分` }}
                        </v-chip>
                        <v-chip
                          v-if="res.validate_status === 'valid'"
                          size="x-small"
                          color="success"
                          variant="tonal"
                        >
                          链接有效
                        </v-chip>
                        <v-chip v-if="res.resolution" size="x-small" color="info" variant="tonal">
                          {{ res.resolution }}
                        </v-chip>
                        <v-chip v-if="res.size" size="x-small" variant="tonal">
                          {{ res.size }}
                        </v-chip>
                        <v-chip
                          v-for="tag in res.tags"
                          :key="tag"
                          size="x-small"
                          variant="outlined"
                        >
                          {{ tag }}
                        </v-chip>
                        <v-chip
                          v-if="res.already_transferred"
                          size="x-small"
                          color="success"
                          variant="outlined"
                        >
                          已转存过
                        </v-chip>
                      </div>
                      <div class="re0-resource-sub">
                        <span v-if="res.user">分享者：{{ res.user }}</span>
                        <span v-if="res.posted_at">时间：{{ res.posted_at }}</span>
                        <span>ID：{{ res.slug }}</span>
                      </div>
                    </div>

                    <div class="re0-resource-cta">
                      <v-btn
                        size="small"
                        :color="res.unlock_points > 0 ? 'warning' : 'primary'"
                        :loading="transferringSlug === res.slug"
                        prepend-icon="mdi-cloud-upload"
                        @click="requestRe0Transfer(res, false)"
                      >
                        {{ res.unlock_points > 0 ? '解锁并转存' : '转存到 115' }}
                      </v-btn>
                    </div>
                  </v-card-text>
                </v-card>
              </div>
            </div>
          </div>
        </div>

        <!-- Tab 2: 手动输入 115 链接批量/选文件转存 -->
        <div v-else-if="activeTab === 'share'">
          <v-textarea
            v-model="shareInputText"
            label="粘贴 115 分享链接或混合文案（支持多行，自动识别 115.com / 115cdn.com / anxia.com 与提取码）"
            placeholder="例如：&#10;https://115cdn.com/s/sw3example1?password=abcd&#10;资源名 https://115.com/s/sw3example2 提取码：efgh"
            rows="4"
            variant="outlined"
            density="comfortable"
            auto-grow
          />

          <div class="re0-dir-bar">
            <v-text-field
              v-model="shareManualCode"
              label="可选独立提取码（单链接未附带密码时生效）"
              density="compact"
              variant="outlined"
              hide-details
              class="re0-code-input"
            />
            <v-text-field
              v-model="shareTargetDir"
              label="115 转存目标目录（默认使用设置的接收目录，可临时修改）"
              density="compact"
              variant="outlined"
              hide-details
              class="re0-grow-input"
            />
            <v-switch
              v-model="shareAutoOrganize"
              label="转存后触发 MP 整理"
              color="primary"
              density="compact"
              hide-details
            />
          </div>

          <div class="re0-action-row">
            <v-btn
              variant="tonal"
              color="secondary"
              :loading="parsingShares"
              prepend-icon="mdi-text-search"
              @click="parseShareInput"
            >
              解析链接与提取码
            </v-btn>
            <v-btn
              color="primary"
              :loading="transferringShares"
              prepend-icon="mdi-cloud-download"
              @click="runBatchShareTransfer"
            >
              一键整包转存
            </v-btn>
          </div>

          <!-- 已解析链接预览表（可点任意一条预览文件树并勾选子文件） -->
          <div v-if="parsedShares.length > 0" class="re0-section-gap">
            <div class="re0-sub-heading">已识别链接（{{ parsedShares.length }} 条）</div>
            <v-table density="compact">
              <thead>
                <tr>
                  <th>分享码</th>
                  <th>域名</th>
                  <th>提取码</th>
                  <th>规范化地址</th>
                  <th class="re0-col-right">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="link in parsedShares" :key="link.share_code">
                  <td><code>{{ link.share_code }}</code></td>
                  <td>{{ link.domain }}</td>
                  <td>
                    <v-chip
                      size="x-small"
                      :color="link.receive_code ? 'success' : 'warning'"
                      variant="tonal"
                    >
                      {{ link.receive_code ? '已识别' : '未提供' }}
                    </v-chip>
                  </td>
                  <td class="re0-ellipsis-cell">{{ link.normalized_url }}</td>
                  <td class="re0-col-right">
                    <v-btn
                      size="x-small"
                      variant="tonal"
                      color="primary"
                      prepend-icon="mdi-file-tree"
                      @click="openSharePreview(link, 0)"
                    >
                      预览选文件
                    </v-btn>
                  </td>
                </tr>
              </tbody>
            </v-table>
          </div>

          <v-alert
            v-if="invalidShareLines.length > 0"
            type="warning"
            variant="tonal"
            density="compact"
            class="re0-section-gap"
          >
            以下 {{ invalidShareLines.length }} 行包含 URL 但非 115 分享链接已忽略：{{ invalidShareLines.join('；') }}
          </v-alert>

          <!-- 批量转存结果回执 -->
          <div v-if="batchTransferResult" class="re0-section-gap">
            <div class="re0-sub-heading">
              转存回执：成功 {{ batchTransferResult.succeeded }} / {{ batchTransferResult.total }}
            </div>
            <v-table density="compact">
              <thead>
                <tr>
                  <th>分享码</th>
                  <th>状态</th>
                  <th>目标目录</th>
                  <th>详情</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, idx) in batchTransferResult.results" :key="`${row.share_code}-${idx}`">
                  <td><code>{{ row.share_code || '-' }}</code></td>
                  <td>
                    <v-chip size="x-small" :color="row.success ? 'success' : 'error'" variant="flat">
                      {{ row.success ? '成功' : '失败' }}
                    </v-chip>
                  </td>
                  <td>{{ row.target_dir }}</td>
                  <td>{{ row.message }}</td>
                </tr>
              </tbody>
            </v-table>
          </div>
        </div>

        <!-- Tab 3: MP 订阅自动搜转与转存历史 -->
        <div v-else>
          <div class="re0-action-row">
            <v-btn
              color="primary"
              :loading="runningSync"
              prepend-icon="mdi-play-circle"
              @click="triggerSubscribeSync"
            >
              立即执行一次订阅巡检
            </v-btn>
            <v-select
              v-model="historyFilter"
              :items="historyFilterOptions"
              label="历史筛选"
              density="compact"
              variant="outlined"
              hide-details
              class="re0-type-select"
              @update:model-value="loadHistory"
            />
            <v-btn
              size="small"
              variant="text"
              :loading="historyLoading"
              prepend-icon="mdi-refresh"
              @click="loadHistory"
            >
              刷新历史
            </v-btn>
            <v-btn
              size="small"
              variant="tonal"
              color="warning"
              @click="clearRecords(true, false)"
            >
              清空历史
            </v-btn>
            <v-btn
              size="small"
              variant="text"
              color="error"
              @click="clearRecords(false, true)"
            >
              重置去重缓存
            </v-btn>
          </div>

          <v-card v-if="syncRunResult" variant="tonal" class="re0-section-gap">
            <v-card-text>
              <div class="re0-sub-heading">{{ syncRunResult.message }}</div>
              <v-table v-if="syncRunResult.items.length > 0" density="compact">
                <thead>
                  <tr>
                    <th>订阅名称</th>
                    <th>状态</th>
                    <th>目标目录</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(item, idx) in syncRunResult.items" :key="`${item.media_identity}-${idx}`">
                    <td>{{ item.name }}<span v-if="item.season"> S{{ item.season }}</span></td>
                    <td>
                      <v-chip
                        size="x-small"
                        :color="
                          item.status === 'transferred'
                            ? 'success'
                            : item.status === 'failed'
                              ? 'error'
                              : 'info'
                        "
                        variant="flat"
                      >
                        {{ item.status }}
                      </v-chip>
                    </td>
                    <td>{{ item.target_dir || '-' }}</td>
                    <td>{{ item.detail }}</td>
                  </tr>
                </tbody>
              </v-table>
            </v-card-text>
          </v-card>

          <div class="re0-section-gap">
            <v-table density="compact">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>来源</th>
                  <th>任务 / 标题</th>
                  <th>目录</th>
                  <th>积分</th>
                  <th>状态</th>
                  <th>结果</th>
                  <th class="re0-col-right">步骤</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="historyItems.length === 0">
                  <td colspan="8" class="re0-empty-hint">暂无转存历史记录</td>
                </tr>
                <tr v-for="rec in historyItems" :key="rec.id">
                  <td>{{ rec.created_at }}</td>
                  <td>
                    <v-chip size="x-small" variant="tonal">{{ sourceLabel(rec.source) }}</v-chip>
                  </td>
                  <td>{{ rec.title }}</td>
                  <td>{{ rec.target_dir || '-' }}</td>
                  <td>{{ rec.unlock_points }}</td>
                  <td>
                    <v-chip
                      size="x-small"
                      :color="rec.status === 'success' ? 'success' : 'error'"
                      variant="flat"
                    >
                      {{ rec.status === 'success' ? '成功' : '失败' }}
                    </v-chip>
                  </td>
                  <td>{{ rec.message }}</td>
                  <td class="re0-col-right">
                    <v-btn
                      v-if="rec.steps && rec.steps.length > 0"
                      size="x-small"
                      variant="tonal"
                      color="primary"
                      prepend-icon="mdi-timeline-text-outline"
                      @click="openHistoryTimeline(rec)"
                    >
                      时间轴
                    </v-btn>
                    <span v-else class="re0-muted-dash">-</span>
                  </td>
                </tr>
              </tbody>
            </v-table>
          </div>
        </div>
      </v-card-text>
    </v-card>

    <!-- 115 分享文件树预览与勾选子文件弹窗 -->
    <v-dialog v-model="previewDialog" max-width="760">
      <v-card>
        <v-card-title class="re0-dialog-title">
          <span>预览 115 分享内容 · {{ previewData?.share_title || previewLink?.share_code }}</span>
          <v-btn icon="mdi-close" variant="text" size="small" @click="previewDialog = false" />
        </v-card-title>
        <v-divider />
        <v-card-text>
          <div class="re0-breadcrumb-bar">
            <v-btn
              v-for="crumb in previewBreadcrumbs"
              :key="crumb.cid"
              size="x-small"
              variant="text"
              @click="previewLink && openSharePreview(previewLink, crumb.cid, crumb.name)"
            >
              / {{ crumb.name }}
            </v-btn>
            <span v-if="previewData" class="re0-meta-right">
              共 {{ previewData.total_count }} 项 · {{ formatBytes(previewData.total_size) }}
            </span>
          </div>

          <div v-if="previewLoading" class="re0-empty-hint">正在通过 share_snap 读取文件列表...</div>
          <div v-else-if="!previewData || previewData.items.length === 0" class="re0-empty-hint">
            当前目录下暂无可展示的文件条目。
          </div>
          <v-table v-else density="compact">
            <thead>
              <tr>
                <th class="re0-col-check">
                  <v-checkbox-btn
                    :model-value="
                      previewData.items.length > 0 &&
                      selectedFileIds.length === previewData.items.length
                    "
                    @update:model-value="togglePreviewSelectAll"
                  />
                </th>
                <th>名称</th>
                <th>大小</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="node in previewData.items" :key="node.file_id">
                <td>
                  <v-checkbox-btn v-model="selectedFileIds" :value="node.file_id" />
                </td>
                <td>
                  <v-btn
                    v-if="node.is_dir"
                    variant="text"
                    size="small"
                    prepend-icon="mdi-folder"
                    @click="enterFolder(node)"
                  >
                    {{ node.name }}
                  </v-btn>
                  <span v-else>{{ node.name }}</span>
                </td>
                <td>{{ node.is_dir ? '文件夹' : formatBytes(node.size) }}</td>
              </tr>
            </tbody>
          </v-table>
        </v-card-text>
        <v-divider />
        <v-card-actions>
          <span class="re0-selected-count">已勾选 {{ selectedFileIds.length }} 项</span>
          <v-spacer />
          <v-btn variant="text" @click="previewDialog = false">取消</v-btn>
          <v-btn
            color="primary"
            :loading="transferringShares"
            :disabled="selectedFileIds.length === 0"
            @click="transferSelectedPreviewFiles"
          >
            仅转存勾选条目
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 实时执行步骤时间轴与历史步骤回看弹窗 -->
    <TimelineDialog
      v-model="timelineDialog"
      :task="activeTask"
      :retrying="retryingTask"
      @retry="handleRetryTask"
    />

    <!-- 付费积分资源兜底二次确认弹窗 -->
    <v-dialog v-model="paidConfirmDialog" max-width="460">
      <v-card>
        <v-card-title>确认消耗积分解锁资源？</v-card-title>
        <v-card-text v-if="pendingPaidResource">
          <p>
            资源：<strong>{{ pendingPaidResource.title }}</strong>
          </p>
          <p>
            需要消耗 <strong>{{ pendingPaidResource.unlock_points }}</strong> 积分。
            确认后将向 re0.me 请求解锁并转存至 <code>{{ re0TargetDir || '默认目录' }}</code>。
          </p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="paidConfirmDialog = false">取消</v-btn>
          <v-btn color="warning" variant="flat" @click="confirmPaidFallback">确认消耗并转存</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
.re0-plugin-root {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.re0-header-body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.re0-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.re0-title-text {
  font-size: 16px;
  font-weight: 600;
}

.re0-header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.re0-section-gap {
  margin-top: 8px;
}

.re0-alert-flex {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.re0-tab-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.re0-search-bar,
.re0-dir-bar,
.re0-action-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.re0-dir-bar {
  margin-top: 10px;
}

.re0-action-row {
  margin-top: 10px;
}

.re0-grow-input {
  flex: 1 1 280px;
}

.re0-type-select {
  flex: 0 1 190px;
}

.re0-code-input {
  flex: 0 1 210px;
}

.re0-split-grid {
  display: grid;
  grid-template-columns: minmax(260px, 340px) minmax(0, 1fr);
  gap: 14px;
  margin-top: 14px;
}

@media (max-width: 840px) {
  .re0-split-grid {
    grid-template-columns: 1fr;
  }
}

.re0-sub-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 8px;
}

.re0-empty-hint {
  font-size: 13px;
  opacity: 0.72;
  padding: 16px 8px;
}

.re0-media-list,
.re0-resource-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.re0-media-card {
  cursor: pointer;
}

.re0-media-card-body {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
}

.re0-media-content {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.re0-media-title {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.35;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.re0-media-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  opacity: 0.8;
}

.re0-selected-banner {
  margin-bottom: 10px;
}

.re0-selected-banner-body {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 12px;
}

.re0-selected-info {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.re0-selected-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}

.re0-selected-title {
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
  word-break: break-word;
}

.re0-selected-original {
  font-size: 13px;
  opacity: 0.72;
  word-break: break-word;
}

.re0-selected-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.re0-selected-overview-wrap {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.re0-selected-overview {
  font-size: 12.5px;
  line-height: 1.5;
  opacity: 0.84;
  word-break: break-word;
}

.re0-selected-overview-clamped {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.re0-overview-toggle {
  padding-inline: 4px;
  min-width: 0;
  height: 22px;
}

.re0-resource-card-body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px;
}

.re0-resource-info {
  flex: 1 1 260px;
  min-width: 0;
}

.re0-resource-title {
  font-size: 14px;
  font-weight: 600;
  word-break: break-word;
  margin-bottom: 6px;
}

.re0-chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}

.re0-resource-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
  opacity: 0.75;
}

.re0-resource-cta {
  flex: 0 0 auto;
}

.re0-col-right {
  text-align: right;
}

.re0-col-check {
  width: 48px;
}

.re0-ellipsis-cell {
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.re0-dialog-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.re0-breadcrumb-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  margin-bottom: 8px;
}

.re0-meta-right {
  margin-left: auto;
  font-size: 12px;
  opacity: 0.75;
}

.re0-selected-count {
  font-size: 13px;
  opacity: 0.8;
  padding-left: 8px;
}

.re0-clickable-chip {
  cursor: pointer;
}

.re0-inline-spinner {
  margin-right: 4px;
}

.re0-muted-dash {
  opacity: 0.5;
}
</style>
