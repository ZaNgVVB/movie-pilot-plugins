<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { createPluginApi, formatBytes } from '../api/client'
import type { ShareFileNode, SharePreviewResponse } from '../types/plugin'
import {
  inspectShareNode,
  nodeMatchesEpisodeSet,
  parseEpisodeRangeExpression,
  summarizeDirectoryEpisodes,
  type ParsedEpisodeInfo,
} from '../utils/episodeSelection'

export interface SelectedNodeRecord {
  fileId: string
  name: string
  isDir: boolean
  size: number
  parentCid: string
  parentPath: string
  ancestorCids: string[]
  episodeLabel: string
}

export interface PreviewTransferPayload {
  fileIds: string[]
  fileNames: string[]
  mode: 'selected' | 'all'
  selectedCount: number
  selectedSummary: string
  receiveCode: string
}

const PAGE_SIZE = 200
const MAX_LOAD_ALL_PAGES = 25

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    pluginApi: ReturnType<typeof createPluginApi>
    sourceMode: 're0' | 'share'
    shareUrl: string
    shareCode: string
    receiveCode?: string
    title?: string
    targetDir?: string
    submitting?: boolean
    refreshingLink?: boolean
    reloadNonce?: number
  }>(),
  {
    receiveCode: '',
    title: '',
    targetDir: '',
    submitting: false,
    refreshingLink: false,
    reloadNonce: 0,
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'confirm-transfer', payload: PreviewTransferPayload): void
  (e: 'refresh-link'): void
  (e: 'error', msg: string): void
}>()

const isOpen = computed({
  get: () => props.modelValue,
  set: (val: boolean) => emit('update:modelValue', val),
})

// 目录浏览与分页状态
const loading = ref(false)
const loadingMore = ref(false)
const loadingAll = ref(false)
const stopLoadAllRequested = ref(false)
const previewMeta = ref<SharePreviewResponse | null>(null)
const currentItems = ref<ShareFileNode[]>([])
const breadcrumbs = ref<Array<{ cid: string; name: string }>>([
  { cid: '0', name: '分享根目录' },
])
const loadError = ref('')
const effectiveReceiveCode = ref('')
const manualCodeInput = ref('')
let requestSeq = 0

// 筛选与范围选集控件
const nameFilter = ref('')
const rangeInput = ref('')
const includeSubtitles = ref(true)
const excludeExtras = ref(true)
const selectionHint = ref('')

// 跨目录累积已选集合（key 为 file_id）
const selectedMap = ref<Record<string, SelectedNodeRecord>>({})
const showSelectedDrawer = ref(false)

const currentCid = computed(() => breadcrumbs.value[breadcrumbs.value.length - 1]?.cid ?? '0')
const currentPathLabel = computed(() =>
  breadcrumbs.value.map(b => b.name).join(' / '),
)
const currentAncestorCids = computed(() =>
  breadcrumbs.value
    .slice(1)
    .map(b => b.cid)
    .filter(cid => Boolean(cid) && cid !== '0'),
)

const hasMore = computed(() => Boolean(previewMeta.value?.has_more))
const currentTotalCount = computed(
  () => previewMeta.value?.total_count ?? currentItems.value.length,
)

// 为当前目录已加载的条目建立解析信息索引
const nodeInfoMap = computed(() => {
  const map = new Map<string, ParsedEpisodeInfo>()
  for (const node of currentItems.value) {
    map.set(node.file_id, inspectShareNode(node))
  }
  return map
})

const dirSummary = computed(() =>
  summarizeDirectoryEpisodes(currentItems.value, nodeInfoMap.value),
)

// 关键词过滤后的当前视图条目
const visibleItems = computed(() => {
  const q = nameFilter.value.trim().toLowerCase()
  if (!q) return currentItems.value
  return currentItems.value.filter(node => {
    const info = nodeInfoMap.value.get(node.file_id)
    return (
      node.name.toLowerCase().includes(q) ||
      Boolean(info?.episodeLabel && info.episodeLabel.toLowerCase().includes(q))
    )
  })
})

// 若当前目录的上级文件夹已被整包勾选，展示友好提醒
const selectedAncestor = computed<SelectedNodeRecord | null>(() => {
  for (const ancId of currentAncestorCids.value) {
    const rec = selectedMap.value[ancId]
    if (rec && rec.isDir) {
      return rec
    }
  }
  return null
})

// 计算某个子文件夹内已跨目录勾选的子孙条目数（用于在根目录展示提示徽标）
const descendantCountByDirId = computed(() => {
  const counts: Record<string, number> = {}
  for (const rec of Object.values(selectedMap.value)) {
    for (const ancId of rec.ancestorCids) {
      counts[ancId] = (counts[ancId] || 0) + 1
    }
  }
  return counts
})

const selectedList = computed(() => Object.values(selectedMap.value))
const selectedCount = computed(() => selectedList.value.length)
const selectedTotalSize = computed(() =>
  selectedList.value.reduce((acc, item) => acc + (item.isDir ? 0 : item.size), 0),
)

const selectedGroups = computed(() => {
  const groups = new Map<string, { path: string; parentCid: string; items: SelectedNodeRecord[] }>()
  for (const rec of selectedList.value) {
    const key = `${rec.parentCid}::${rec.parentPath}`
    const existing = groups.get(key)
    if (existing) {
      existing.items.push(rec)
    } else {
      groups.set(key, {
        path: rec.parentPath,
        parentCid: rec.parentCid,
        items: [rec],
      })
    }
  }
  return Array.from(groups.values())
})

const selectedDirCount = computed(() => selectedGroups.value.length)

const visibleSelectedCount = computed(() =>
  visibleItems.value.filter(node => Boolean(selectedMap.value[node.file_id])).length,
)

const allVisibleSelected = computed(
  () =>
    visibleItems.value.length > 0 &&
    visibleSelectedCount.value === visibleItems.value.length,
)

const someVisibleSelected = computed(
  () =>
    visibleSelectedCount.value > 0 &&
    visibleSelectedCount.value < visibleItems.value.length,
)

// 实时预览范围输入将匹配多少条目
const rangeMatchPreview = computed(() => {
  const raw = rangeInput.value.trim()
  if (!raw) return null
  const parsed = parseEpisodeRangeExpression(raw, {
    min: dirSummary.value.minEpisode,
    max: dirSummary.value.maxEpisode,
  })
  const matchedNodes = collectNodesByEpisodes(parsed.episodes)
  return {
    parsed,
    matchedCount: matchedNodes.length,
  }
})

function collectNodesByEpisodes(targetEpisodes: Set<number>): ShareFileNode[] {
  if (targetEpisodes.size === 0) return []
  const matched: ShareFileNode[] = []
  for (const node of currentItems.value) {
    const info = nodeInfoMap.value.get(node.file_id)
    if (!info || info.kind === 'dir') continue
    if (excludeExtras.value && info.isExtra) continue
    if (info.kind === 'video') {
      if (nodeMatchesEpisodeSet(info, targetEpisodes)) {
        matched.push(node)
      }
    } else if (info.kind === 'subtitle' && includeSubtitles.value) {
      if (nodeMatchesEpisodeSet(info, targetEpisodes)) {
        matched.push(node)
      }
    }
  }
  return matched
}

function buildRecord(node: ShareFileNode): SelectedNodeRecord {
  const info = nodeInfoMap.value.get(node.file_id)
  return {
    fileId: node.file_id,
    name: node.name,
    isDir: node.is_dir,
    size: node.size,
    parentCid: currentCid.value,
    parentPath: currentPathLabel.value,
    ancestorCids: [...currentAncestorCids.value],
    episodeLabel: info?.episodeLabel || '',
  }
}

/**
 * 写入勾选集合并维护父子互斥，防止 115 同时转存父目录与子文件造成重复落盘。
 */
function addNodesToSelection(nodes: ShareFileNode[]) {
  if (nodes.length === 0) return
  const next: Record<string, SelectedNodeRecord> = { ...selectedMap.value }
  let removedAncestors = 0
  let mergedDescendants = 0

  // 若勾选当前目录子项，先解除已勾选的祖先文件夹
  for (const ancId of currentAncestorCids.value) {
    if (next[ancId]?.isDir) {
      delete next[ancId]
      removedAncestors += 1
    }
  }

  for (const node of nodes) {
    // 若勾选了某个文件夹，自动清理其内部已零散勾选的子孙项
    if (node.is_dir) {
      const folderId = String(node.cid || node.file_id)
      for (const [existingId, existingRec] of Object.entries(next)) {
        if (existingRec.ancestorCids.includes(folderId)) {
          delete next[existingId]
          mergedDescendants += 1
        }
      }
    }
    next[node.file_id] = buildRecord(node)
  }

  selectedMap.value = next

  if (removedAncestors > 0) {
    selectionHint.value = '已自动取消上级文件夹整包勾选，改为仅转存所选子项（避免重复转存）'
  } else if (mergedDescendants > 0) {
    selectionHint.value = `已整包勾选文件夹，自动合并其下原有 ${mergedDescendants} 项单项勾选`
  }
}

function removeFileIds(fileIds: string[]) {
  if (fileIds.length === 0) return
  const next: Record<string, SelectedNodeRecord> = { ...selectedMap.value }
  for (const fid of fileIds) {
    delete next[fid]
  }
  selectedMap.value = next
}

function toggleSingleNode(node: ShareFileNode) {
  if (selectedMap.value[node.file_id]) {
    removeFileIds([node.file_id])
  } else {
    addNodesToSelection([node])
  }
}

function toggleSelectAllVisible() {
  if (allVisibleSelected.value) {
    removeFileIds(visibleItems.value.map(n => n.file_id))
  } else {
    addNodesToSelection(visibleItems.value)
  }
}

function clearCurrentDirSelection() {
  const curCid = currentCid.value
  const toRemove = Object.values(selectedMap.value)
    .filter(r => r.parentCid === curCid)
    .map(r => r.fileId)
  removeFileIds(toRemove)
  selectionHint.value = toRemove.length > 0 ? `已取消当前目录 ${toRemove.length} 项勾选` : ''
}

function clearAllSelection() {
  selectedMap.value = {}
  selectionHint.value = '已清空全部跨目录勾选项'
}

function clearAncestorSelection() {
  if (!selectedAncestor.value) return
  const name = selectedAncestor.value.name
  removeFileIds([selectedAncestor.value.fileId])
  selectionHint.value = `已取消上级文件夹「${name}」的整包勾选，现在可自由勾选单集`
}

function selectByPreset(mode: 'main_videos' | 'videos_and_subs' | 'subtitles_only') {
  const matched = currentItems.value.filter(node => {
    const info = nodeInfoMap.value.get(node.file_id)
    if (!info || info.kind === 'dir') return false
    if (mode === 'main_videos') {
      return info.kind === 'video' && (!excludeExtras.value || !info.isExtra)
    }
    if (mode === 'videos_and_subs') {
      if (excludeExtras.value && info.isExtra) return false
      return info.kind === 'video' || info.kind === 'subtitle'
    }
    return info.kind === 'subtitle'
  })

  if (matched.length === 0) {
    selectionHint.value = '当前目录已加载项中未匹配到符合条件的文件'
    return
  }
  addNodesToSelection(matched)
  const label =
    mode === 'main_videos'
      ? '正片视频'
      : mode === 'videos_and_subs'
        ? '视频与字幕'
        : '字幕文件'
  selectionHint.value = `已在当前目录勾选 ${matched.length} 个${label}`
}

function applyEpisodeRange(replaceCurrentDir: boolean) {
  const raw = rangeInput.value.trim()
  if (!raw) {
    selectionHint.value = '请先输入集数范围，例如 1-12 或 1-5, 8, 10-12'
    return
  }
  const parsed = parseEpisodeRangeExpression(raw, {
    min: dirSummary.value.minEpisode,
    max: dirSummary.value.maxEpisode,
  })
  if (parsed.episodes.size === 0) {
    selectionHint.value = `无法解析集数范围：${raw}（示例：1-12, 15, 20-24）`
    return
  }

  const matched = collectNodesByEpisodes(parsed.episodes)
  if (replaceCurrentDir) {
    const curCid = currentCid.value
    const curDirIds = Object.values(selectedMap.value)
      .filter(r => r.parentCid === curCid)
      .map(r => r.fileId)
    removeFileIds(curDirIds)
  }

  if (matched.length === 0) {
    const moreTip = hasMore.value ? '（当前目录还有未加载分页，可先点「加载全部」再重试）' : ''
    selectionHint.value = `当前目录未匹配到指定集数${moreTip}`
    return
  }

  addNodesToSelection(matched)
  const invalidTip =
    parsed.invalidTokens.length > 0
      ? `（忽略无效片段：${parsed.invalidTokens.join('、')}）`
      : ''
  const actionLabel = replaceCurrentDir ? '已替换为' : '已叠加勾选'
  selectionHint.value = `${actionLabel} ${matched.length} 个文件${invalidTip}`
}

function applyQuickRangeChip(expr: string) {
  rangeInput.value = expr
  applyEpisodeRange(false)
}

async function fetchDirectoryPage(cid: string, offset: number, append: boolean) {
  if (!props.shareUrl) return false
  const seq = ++requestSeq
  loadError.value = ''
  if (append) {
    loadingMore.value = true
  } else {
    loading.value = true
  }

  try {
    const res = await props.pluginApi.post<SharePreviewResponse>('share/preview', {
      url: props.shareUrl,
      receive_code: effectiveReceiveCode.value || '',
      cid: cid || '0',
      limit: PAGE_SIZE,
      offset,
    })
    if (seq !== requestSeq || !isOpen.value) {
      return false
    }
    if (!res.success || !res.data) {
      const msg = res.message || '获取 115 分享目录树失败'
      loadError.value = msg
      emit('error', msg)
      return false
    }

    previewMeta.value = res.data
    if (append) {
      const seen = new Set(currentItems.value.map(item => item.file_id))
      const extra = res.data.items.filter(item => !seen.has(item.file_id))
      currentItems.value = [...currentItems.value, ...extra]
    } else {
      currentItems.value = res.data.items
    }
    return true
  } catch (err) {
    if (seq !== requestSeq) return false
    const msg = `预览分享内容异常：${err instanceof Error ? err.message : String(err)}`
    loadError.value = msg
    emit('error', msg)
    return false
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

async function navigateToCid(cid: string, folderName?: string) {
  const safeCid = String(cid || '0').trim() || '0'
  stopLoadAllRequested.value = true
  loadingAll.value = false
  nameFilter.value = ''
  selectionHint.value = ''
  if (safeCid === '0') {
    breadcrumbs.value = [{ cid: '0', name: '分享根目录' }]
  } else if (folderName) {
    const idx = breadcrumbs.value.findIndex(b => b.cid === safeCid)
    if (idx >= 0) {
      breadcrumbs.value = breadcrumbs.value.slice(0, idx + 1)
    } else {
      breadcrumbs.value = [...breadcrumbs.value, { cid: safeCid, name: folderName }]
    }
  }
  currentItems.value = []
  await fetchDirectoryPage(safeCid, 0, false)
}

function enterFolder(node: ShareFileNode) {
  if (!node.is_dir) return
  // 保持 19 位 64-bit 目录 ID 为精确字符串，严禁使用 Number() 避免精度丢失
  const nextCid = String(node.cid || node.file_id || '').trim()
  if (nextCid && nextCid !== '0') {
    navigateToCid(nextCid, node.name)
  }
}

async function loadNextPage() {
  if (loading.value || loadingMore.value || !hasMore.value) return
  await fetchDirectoryPage(currentCid.value, currentItems.value.length, true)
}

async function loadAllPagesInCurrentDir() {
  if (loading.value || loadingMore.value || loadingAll.value || !hasMore.value) return
  loadingAll.value = true
  stopLoadAllRequested.value = false
  const targetCid = currentCid.value
  let pagesLoaded = 0

  try {
    while (
      isOpen.value &&
      !stopLoadAllRequested.value &&
      currentCid.value === targetCid &&
      hasMore.value &&
      pagesLoaded < MAX_LOAD_ALL_PAGES
    ) {
      const prevLen = currentItems.value.length
      const ok = await fetchDirectoryPage(targetCid, prevLen, true)
      if (!ok || currentItems.value.length <= prevLen) {
        break
      }
      pagesLoaded += 1
    }
  } finally {
    loadingAll.value = false
  }
}

function cancelLoadAll() {
  stopLoadAllRequested.value = true
}

function submitSelected() {
  if (selectedCount.value === 0) return
  const fileIds = Object.keys(selectedMap.value)
  const fileNames = selectedList.value.map(item => item.name).filter(Boolean)
  const summary = `跨 ${selectedDirCount.value} 个目录勾选 ${fileIds.length} 项`
  emit('confirm-transfer', {
    fileIds,
    fileNames,
    mode: 'selected',
    selectedCount: fileIds.length,
    selectedSummary: summary,
    receiveCode: effectiveReceiveCode.value,
  })
}

function submitWholeShare() {
  emit('confirm-transfer', {
    fileIds: [],
    fileNames: [],
    mode: 'all',
    selectedCount: 0,
    selectedSummary: '整包转存',
    receiveCode: effectiveReceiveCode.value,
  })
}

async function retryWithManualCode() {
  effectiveReceiveCode.value = manualCodeInput.value.trim()
  currentItems.value = []
  await fetchDirectoryPage(currentCid.value, 0, false)
}

function nodeIcon(node: ShareFileNode): string {
  const info = nodeInfoMap.value.get(node.file_id)
  if (!info || info.kind === 'dir') return 'mdi-folder'
  if (info.kind === 'video') return 'mdi-filmstrip'
  if (info.kind === 'subtitle') return 'mdi-subtitles-outline'
  return 'mdi-file-outline'
}

// 每次打开弹窗、切换分享链接/访问码或强制刷新时重置状态并加载根目录
watch(
  () => [props.modelValue, props.shareUrl, props.receiveCode, props.reloadNonce] as const,
  ([open, url, code, nonce], prev) => {
    if (!open) {
      stopLoadAllRequested.value = true
      loadingAll.value = false
      requestSeq += 1
      return
    }
    const prevOpen = prev?.[0]
    const prevUrl = prev?.[1]
    const prevCode = prev?.[2]
    const prevNonce = prev?.[3]
    if (!prevOpen || url !== prevUrl || code !== prevCode || nonce !== prevNonce) {
      effectiveReceiveCode.value = (code || '').trim()
      manualCodeInput.value = effectiveReceiveCode.value
      selectedMap.value = {}
      showSelectedDrawer.value = false
      rangeInput.value = ''
      nameFilter.value = ''
      selectionHint.value = ''
      previewMeta.value = null
      currentItems.value = []
      breadcrumbs.value = [{ cid: '0', name: '分享根目录' }]
      if (url) {
        fetchDirectoryPage('0', 0, false)
      }
    }
  },
  { immediate: true },
)
</script>

<template>
  <v-dialog v-model="isOpen" max-width="920" scrollable>
    <v-card class="re0-sp-card">
      <!-- 弹窗顶栏 -->
      <v-card-title class="re0-sp-header">
        <div class="re0-sp-header-left">
          <v-chip
            size="x-small"
            :color="sourceMode === 're0' ? 'primary' : 'secondary'"
            variant="flat"
          >
            {{ sourceMode === 're0' ? 'Re0 预览选集' : '115 分享选文件' }}
          </v-chip>
          <span class="re0-sp-title">
            {{ title || previewMeta?.share_title || shareCode || '预览分享内容' }}
          </span>
        </div>
        <v-btn icon="mdi-close" variant="text" size="small" @click="isOpen = false" />
      </v-card-title>

      <v-divider />

      <v-card-text class="re0-sp-body">
        <!-- 目标目录与分享元信息 -->
        <div class="re0-sp-meta-bar">
          <v-chip v-if="shareCode" size="x-small" variant="tonal" prepend-icon="mdi-link-variant">
            {{ shareCode }}
          </v-chip>
          <v-chip v-if="targetDir" size="x-small" variant="tonal" prepend-icon="mdi-folder-move-outline">
            目标：{{ targetDir }}
          </v-chip>
          <v-chip
            v-if="previewMeta && previewMeta.total_size > 0"
            size="x-small"
            variant="outlined"
          >
            分享总大小 {{ formatBytes(previewMeta.total_size) }}
          </v-chip>
          <span class="re0-sp-loaded-stat">
            当前目录已加载 {{ currentItems.length }} / {{ currentTotalCount }} 项
          </span>
        </div>

        <!-- 面包屑导航 -->
        <div class="re0-sp-breadcrumb-bar">
          <v-btn
            v-for="crumb in breadcrumbs"
            :key="crumb.cid"
            size="x-small"
            variant="text"
            class="re0-sp-crumb-btn"
            @click="navigateToCid(crumb.cid, crumb.name)"
          >
            / {{ crumb.name }}
          </v-btn>
        </div>

        <!-- 上级目录已整包勾选提示 -->
        <v-alert
          v-if="selectedAncestor"
          type="info"
          variant="tonal"
          density="compact"
          class="re0-sp-alert"
        >
          <div class="re0-sp-alert-row">
            <span>
              上级文件夹「{{ selectedAncestor.name }}」已被整包勾选；如只需其中部分集数，可直接勾选下方子项（将自动切换为仅转存子项）。
            </span>
            <v-btn size="x-small" variant="tonal" color="primary" @click="clearAncestorSelection">
              取消上级整包勾选
            </v-btn>
          </div>
        </v-alert>

        <!-- 选集与快捷筛选工具栏 -->
        <div v-if="!loading && currentItems.length > 0" class="re0-sp-toolbar">
          <div class="re0-sp-toolbar-row">
            <v-text-field
              v-model="nameFilter"
              label="过滤当前目录文件名 / 集号"
              density="compact"
              variant="outlined"
              hide-details
              clearable
              prepend-inner-icon="mdi-filter-outline"
              class="re0-sp-filter-input"
            />
            <div class="re0-sp-quick-btns">
              <v-btn
                size="small"
                variant="tonal"
                color="primary"
                @click="toggleSelectAllVisible"
              >
                {{ allVisibleSelected ? '取消当前视图' : '全选当前视图' }}
              </v-btn>
              <v-btn
                v-if="dirSummary.mainVideoCount > 0"
                size="small"
                variant="tonal"
                @click="selectByPreset('main_videos')"
              >
                仅正片视频 ({{ dirSummary.mainVideoCount }})
              </v-btn>
              <v-btn
                v-if="dirSummary.videoCount > 0 && dirSummary.subtitleCount > 0"
                size="small"
                variant="tonal"
                @click="selectByPreset('videos_and_subs')"
              >
                视频+字幕
              </v-btn>
              <v-btn
                v-if="dirSummary.subtitleCount > 0"
                size="small"
                variant="text"
                @click="selectByPreset('subtitles_only')"
              >
                仅字幕 ({{ dirSummary.subtitleCount }})
              </v-btn>
              <v-btn
                size="small"
                variant="text"
                color="warning"
                @click="clearCurrentDirSelection"
              >
                清空本目录
              </v-btn>
            </div>
          </div>

          <!-- 剧集范围快捷勾选条 -->
          <div
            v-if="dirSummary.videoCount > 0 || dirSummary.subtitleCount > 0"
            class="re0-sp-range-box"
          >
            <div class="re0-sp-range-row">
              <v-text-field
                v-model="rangeInput"
                label="剧集范围勾选（如 1-12, 15, 20-24 或 13-）"
                density="compact"
                variant="outlined"
                hide-details
                clearable
                prepend-inner-icon="mdi-playlist-check"
                class="re0-sp-range-input"
                @keyup.enter="applyEpisodeRange(false)"
              />
              <v-checkbox
                v-model="includeSubtitles"
                label="连带同集字幕"
                density="compact"
                hide-details
                class="re0-sp-inline-check"
              />
              <v-checkbox
                v-model="excludeExtras"
                label="排除花絮"
                density="compact"
                hide-details
                class="re0-sp-inline-check"
              />
              <v-btn
                size="small"
                color="primary"
                variant="tonal"
                :disabled="!rangeInput.trim()"
                @click="applyEpisodeRange(false)"
              >
                叠加勾选
              </v-btn>
              <v-btn
                size="small"
                color="secondary"
                variant="text"
                :disabled="!rangeInput.trim()"
                @click="applyEpisodeRange(true)"
              >
                仅选此范围
              </v-btn>
            </div>

            <div class="re0-sp-range-meta">
              <span v-if="dirSummary.episodeNumbers.length > 0" class="re0-sp-ep-summary">
                当前已加载识别到
                <strong>E{{ String(dirSummary.minEpisode).padStart(2, '0') }}–E{{ String(dirSummary.maxEpisode).padStart(2, '0') }}</strong>
                （共 {{ dirSummary.episodeNumbers.length }} 集）
              </span>
              <span v-else class="re0-sp-ep-summary">
                当前目录暂未从文件名中识别到标准集号，可直接下方手动勾选或进入子季文件夹
              </span>

              <span
                v-if="rangeMatchPreview"
                class="re0-sp-range-live"
              >
                · 当前表达式匹配 <strong>{{ rangeMatchPreview.matchedCount }}</strong> 项
              </span>

              <div v-if="dirSummary.quickRanges.length > 0" class="re0-sp-quick-chips">
                <v-chip
                  v-for="qr in dirSummary.quickRanges"
                  :key="qr.expr"
                  size="x-small"
                  variant="tonal"
                  color="primary"
                  class="re0-sp-clickable-chip"
                  @click="applyQuickRangeChip(qr.expr)"
                >
                  + {{ qr.label }}
                </v-chip>
              </div>
            </div>
          </div>

          <div v-if="selectionHint" class="re0-sp-selection-hint">
            {{ selectionHint }}
          </div>
        </div>

        <!-- 错误/加载/文件列表 -->
        <v-alert
          v-if="loadError"
          type="error"
          variant="tonal"
          density="compact"
          class="re0-sp-alert"
        >
          <div class="re0-sp-error-block">
            <span>{{ loadError }}</span>
            <div class="re0-sp-error-actions">
              <v-text-field
                v-model="manualCodeInput"
                label="输入/修正 4 位访问码"
                density="compact"
                variant="outlined"
                hide-details
                class="re0-sp-code-retry-input"
                @keyup.enter="retryWithManualCode"
              />
              <v-btn
                size="small"
                variant="tonal"
                color="primary"
                :loading="loading"
                @click="retryWithManualCode"
              >
                重试预览
              </v-btn>
              <v-btn
                v-if="sourceMode === 're0'"
                size="small"
                variant="text"
                color="warning"
                :loading="refreshingLink"
                prepend-icon="mdi-refresh"
                @click="emit('refresh-link')"
              >
                重新获取链接
              </v-btn>
            </div>
          </div>
        </v-alert>

        <div v-if="loading" class="re0-sp-empty">
          <v-progress-circular indeterminate size="20" width="2" color="primary" class="re0-sp-spinner" />
          正在通过 115 share_snap 读取目录树...
        </div>
        <div v-else-if="currentItems.length === 0" class="re0-sp-empty">
          <span>当前目录下暂无可展示的文件条目。</span>
          <v-btn
            size="x-small"
            variant="tonal"
            color="primary"
            prepend-icon="mdi-refresh"
            @click="fetchDirectoryPage(currentCid, 0, false)"
          >
            重新加载
          </v-btn>
          <v-btn
            v-if="sourceMode === 're0' && !loadError"
            size="x-small"
            variant="text"
            color="warning"
            :loading="refreshingLink"
            @click="emit('refresh-link')"
          >
            重新获取链接
          </v-btn>
        </div>
        <div v-else-if="visibleItems.length === 0" class="re0-sp-empty">
          当前过滤条件未匹配任何条目，可清空关键词查看全部 {{ currentItems.length }} 项。
        </div>
        <v-table v-else density="compact" class="re0-sp-table">
          <thead>
            <tr>
              <th class="re0-sp-col-check">
                <v-checkbox-btn
                  :model-value="allVisibleSelected"
                  :indeterminate="someVisibleSelected"
                  @update:model-value="toggleSelectAllVisible"
                />
              </th>
              <th>名称</th>
              <th class="re0-sp-col-tag">识别</th>
              <th class="re0-sp-col-size">大小</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="node in visibleItems"
              :key="node.file_id"
              :class="{ 're0-sp-row-selected': Boolean(selectedMap[node.file_id]) }"
            >
              <td>
                <v-checkbox-btn
                  :model-value="Boolean(selectedMap[node.file_id])"
                  @update:model-value="toggleSingleNode(node)"
                />
              </td>
              <td class="re0-sp-name-cell">
                <v-btn
                  v-if="node.is_dir"
                  variant="text"
                  size="small"
                  prepend-icon="mdi-folder"
                  class="re0-sp-folder-btn"
                  @click="enterFolder(node)"
                >
                  {{ node.name }}
                </v-btn>
                <div v-else class="re0-sp-file-name" @click="toggleSingleNode(node)">
                  <v-icon :icon="nodeIcon(node)" size="16" class="re0-sp-file-icon" />
                  <span class="re0-sp-file-text">{{ node.name }}</span>
                </div>
              </td>
              <td>
                <div class="re0-sp-tag-group">
                  <v-chip
                    v-if="node.is_dir && descendantCountByDirId[String(node.cid || node.file_id)]"
                    size="x-small"
                    color="success"
                    variant="tonal"
                  >
                    内含已选 {{ descendantCountByDirId[String(node.cid || node.file_id)] }} 项
                  </v-chip>
                  <v-chip
                    v-if="nodeInfoMap.get(node.file_id)?.episodeLabel"
                    size="x-small"
                    color="primary"
                    variant="tonal"
                  >
                    {{ nodeInfoMap.get(node.file_id)?.episodeLabel }}
                  </v-chip>
                  <v-chip
                    v-if="nodeInfoMap.get(node.file_id)?.isExtra"
                    size="x-small"
                    color="warning"
                    variant="outlined"
                  >
                    花絮/特典
                  </v-chip>
                  <v-chip
                    v-else-if="nodeInfoMap.get(node.file_id)?.kind === 'subtitle'"
                    size="x-small"
                    variant="outlined"
                  >
                    字幕
                  </v-chip>
                </div>
              </td>
              <td class="re0-sp-col-size">
                {{ node.is_dir ? '文件夹' : formatBytes(node.size) }}
              </td>
            </tr>
          </tbody>
        </v-table>

        <!-- 分页加载条 -->
        <div v-if="!loading && hasMore" class="re0-sp-pagination-bar">
          <span class="re0-sp-page-hint">
            还有 {{ Math.max(0, currentTotalCount - currentItems.length) }} 项未加载（单页 {{ PAGE_SIZE }} 项）
          </span>
          <div class="re0-sp-page-actions">
            <v-btn
              size="small"
              variant="tonal"
              color="primary"
              :loading="loadingMore && !loadingAll"
              :disabled="loadingAll"
              prepend-icon="mdi-chevron-down"
              @click="loadNextPage"
            >
              加载更多 (+{{ PAGE_SIZE }})
            </v-btn>
            <v-btn
              v-if="!loadingAll"
              size="small"
              variant="text"
              color="primary"
              prepend-icon="mdi-download-multiple"
              @click="loadAllPagesInCurrentDir"
            >
              加载当前目录全部
            </v-btn>
            <v-btn
              v-else
              size="small"
              variant="tonal"
              color="warning"
              @click="cancelLoadAll"
            >
              停止加载（已加载 {{ currentItems.length }}）
            </v-btn>
          </div>
        </div>

        <!-- 跨目录已选清单（可展开查看/移除） -->
        <v-card
          v-if="showSelectedDrawer && selectedCount > 0"
          variant="tonal"
          class="re0-sp-selected-panel"
        >
          <v-card-text class="re0-sp-selected-panel-body">
            <div class="re0-sp-selected-panel-head">
              <span>
                跨目录已选清单（{{ selectedCount }} 项 · {{ selectedDirCount }} 个目录）
              </span>
              <v-btn size="x-small" variant="text" color="error" @click="clearAllSelection">
                清空全部
              </v-btn>
            </div>
            <div
              v-for="group in selectedGroups"
              :key="`${group.parentCid}-${group.path}`"
              class="re0-sp-group-block"
            >
              <div class="re0-sp-group-head">
                <span class="re0-sp-group-path">{{ group.path }}（{{ group.items.length }} 项）</span>
                <v-btn
                  size="x-small"
                  variant="text"
                  color="warning"
                  @click="removeFileIds(group.items.map(i => i.fileId))"
                >
                  移除本组
                </v-btn>
              </div>
              <div class="re0-sp-group-chips">
                <v-chip
                  v-for="item in group.items"
                  :key="item.fileId"
                  size="x-small"
                  closable
                  variant="outlined"
                  @click:close="removeFileIds([item.fileId])"
                >
                  {{ item.episodeLabel ? `[${item.episodeLabel}] ` : '' }}{{ item.name }}
                </v-chip>
              </div>
            </div>
          </v-card-text>
        </v-card>
      </v-card-text>

      <v-divider />

      <!-- 底部跨目录汇总与提交区 -->
      <v-card-actions class="re0-sp-footer">
        <div class="re0-sp-footer-left">
          <span class="re0-sp-selected-count">
            已选 <strong>{{ selectedCount }}</strong> 项
            <template v-if="selectedDirCount > 1">（跨 {{ selectedDirCount }} 个目录）</template>
            <template v-if="selectedTotalSize > 0"> · {{ formatBytes(selectedTotalSize) }}</template>
          </span>
          <v-btn
            v-if="selectedCount > 0"
            size="x-small"
            variant="text"
            color="primary"
            @click="showSelectedDrawer = !showSelectedDrawer"
          >
            {{ showSelectedDrawer ? '收起清单' : '查看已选' }}
          </v-btn>
          <v-btn
            v-if="selectedCount > 0"
            size="x-small"
            variant="text"
            color="error"
            @click="clearAllSelection"
          >
            清空
          </v-btn>
        </div>
        <v-spacer />
        <v-btn variant="text" @click="isOpen = false">取消</v-btn>
        <v-btn
          variant="tonal"
          color="secondary"
          :loading="submitting"
          @click="submitWholeShare"
        >
          整包转存
        </v-btn>
        <v-btn
          color="primary"
          variant="flat"
          :loading="submitting"
          :disabled="selectedCount === 0"
          @click="submitSelected"
        >
          仅转存已选 ({{ selectedCount }})
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.re0-sp-card {
  display: flex;
  flex-direction: column;
}

.re0-sp-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.re0-sp-header-left {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.re0-sp-title {
  font-size: 15px;
  font-weight: 600;
  word-break: break-word;
}

.re0-sp-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 74vh;
}

.re0-sp-meta-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.re0-sp-loaded-stat {
  margin-left: auto;
  font-size: 12px;
  opacity: 0.78;
}

.re0-sp-breadcrumb-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px;
}

.re0-sp-crumb-btn {
  text-transform: none;
  min-width: 0;
  padding-inline: 6px;
}

.re0-sp-alert {
  margin-bottom: 0;
}

.re0-sp-error-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.re0-sp-error-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.re0-sp-code-retry-input {
  flex: 0 1 200px;
}

.re0-sp-alert-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.re0-sp-toolbar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  border: 1px solid rgba(128, 128, 128, 0.22);
  border-radius: 8px;
}

.re0-sp-toolbar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.re0-sp-filter-input {
  flex: 1 1 220px;
}

.re0-sp-quick-btns {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.re0-sp-range-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 8px;
  border-top: 1px dashed rgba(128, 128, 128, 0.22);
}

.re0-sp-range-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.re0-sp-range-input {
  flex: 1 1 260px;
}

.re0-sp-inline-check {
  flex: 0 0 auto;
}

.re0-sp-range-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  opacity: 0.84;
}

.re0-sp-ep-summary,
.re0-sp-range-live {
  line-height: 1.4;
}

.re0-sp-quick-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-left: auto;
}

.re0-sp-clickable-chip {
  cursor: pointer;
}

.re0-sp-selection-hint {
  font-size: 12px;
  color: rgb(33, 150, 243);
}

.re0-sp-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  font-size: 13px;
  opacity: 0.76;
  padding: 24px 8px;
}

.re0-sp-spinner {
  flex: 0 0 auto;
}

.re0-sp-table {
  width: 100%;
}

.re0-sp-col-check {
  width: 44px;
}

.re0-sp-col-tag {
  width: 140px;
}

.re0-sp-col-size {
  width: 96px;
  white-space: nowrap;
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.re0-sp-row-selected {
  background-color: rgba(33, 150, 243, 0.08);
}

.re0-sp-name-cell {
  max-width: 460px;
}

.re0-sp-folder-btn {
  text-transform: none;
  justify-content: flex-start;
  max-width: 100%;
}

.re0-sp-file-name {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  padding: 4px 2px;
}

.re0-sp-file-icon {
  flex: 0 0 auto;
  opacity: 0.75;
}

.re0-sp-file-text {
  word-break: break-word;
  line-height: 1.35;
}

.re0-sp-tag-group {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.re0-sp-pagination-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 6px;
  background-color: rgba(128, 128, 128, 0.08);
}

.re0-sp-page-hint {
  font-size: 12.5px;
  opacity: 0.82;
}

.re0-sp-page-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.re0-sp-selected-panel {
  margin-top: 4px;
}

.re0-sp-selected-panel-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
}

.re0-sp-selected-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
}

.re0-sp-group-block {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.re0-sp-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  opacity: 0.85;
}

.re0-sp-group-path {
  font-weight: 500;
}

.re0-sp-group-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.re0-sp-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 10px 16px;
}

.re0-sp-footer-left {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.re0-sp-selected-count {
  font-size: 13px;
}
</style>
