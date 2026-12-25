export interface PresetDirItem {
  label: string
  key: string
  path: string
}

export interface CredentialStatus {
  p115_ready: boolean
  p115_source:
    | 'p115disk_runtime'
    | 'p115disk_config'
    | 'p115strmhelper_config'
    | 'manual_cookie'
    | 'none'
  p115_source_label: string
  p115_disk_name: string
  re0_cookie_configured: boolean
  re0_base_url: string
  re0_circuit_open: boolean
  re0_circuit_reason: string
}

export interface PluginStatusData {
  enabled: boolean
  plugin_id: string
  plugin_version: string
  auto_subscribe_enabled: boolean
  auto_max_points: number
  auto_organize: boolean
  sidebar_nav_enabled: boolean
  credentials: CredentialStatus
  default_target_dir: string
  preset_dirs: PresetDirItem[]
  history_count: number
  dedup_count: number
}

export interface Re0MediaItem {
  tmdb_id: string
  media_type: 'movie' | 'tv'
  media_source: string
  title: string
  original_title: string
  year: string
  poster: string
  overview: string
  source_hint: string
}

export interface Re0ResourceItem {
  slug: string
  href: string
  title: string
  user: string
  posted_at: string
  size: string
  resolution: string
  video_resolution: string[]
  source: string[]
  subtitle_language: string[]
  subtitle_type: string[]
  tags: string[]
  is_free: boolean
  is_unlocked: boolean
  unlock_points: number
  validate_status: string
  already_transferred: boolean
}

export interface Re0SearchResponse {
  query: string
  search_type: string
  items: Re0MediaItem[]
  used_mp_fallback: boolean
  prefer_image_proxy?: boolean
  warning: string
}

export interface Re0ResourceListResponse {
  media_type: 'movie' | 'tv'
  tmdb_id: string
  resources: Re0ResourceItem[]
  media?: Re0MediaItem | null
  prefer_image_proxy?: boolean
  warning: string
}

export interface Re0UnlockResponse {
  status: 'unlocked' | 'confirmation_required' | 'failed'
  slug: string
  title: string
  unlock_points: number
  requires_confirmation: boolean
  already_owned: boolean
  share_code: string
  share_url: string
  receive_code: string
  detail: string
}

export interface Re0TransferResult {
  status: 'transferred' | 'confirmation_required' | 'already_transferred' | 'failed'
  slug: string
  title: string
  unlock_points: number
  requires_confirmation: boolean
  already_owned: boolean
  share_code: string
  target_dir: string
  target_cid: number | null
  organized: boolean
  detail: string
}

export interface ParsedShareLink {
  raw_url: string
  normalized_url: string
  share_code: string
  receive_code: string
  domain: string
}

export interface ShareLinkParseResponse {
  items: ParsedShareLink[]
  invalid_lines: string[]
}

export interface ShareFileNode {
  file_id: string
  name: string
  is_dir: boolean
  size: number
  cid: string
  sha1: string
}

export interface SharePreviewResponse {
  share_code: string
  receive_code: string
  share_title: string
  total_size: number
  total_count: number
  current_cid: string
  offset?: number
  has_more: boolean
  items: ShareFileNode[]
}

export interface SingleShareTransferResult {
  success: boolean
  share_code: string
  normalized_url: string
  target_dir: string
  target_cid: number | null
  selected_count: number
  error_code: string
  message: string
  organized: boolean
}

export interface BatchShareTransferResponse {
  total: number
  succeeded: number
  failed: number
  results: SingleShareTransferResult[]
}

export interface TaskStepItem {
  key: string
  title: string
  status: 'pending' | 'running' | 'success' | 'skipped' | 'failed'
  started_at: string
  finished_at: string
  duration_ms: number | null
  detail: string
}

export interface TransferTaskState {
  task_id: string
  task_type: 're0_transfer' | 'share_transfer'
  title: string
  status: 'queued' | 'running' | 'success' | 'failed' | 'confirmation_required'
  queue_position: number
  created_at: string
  started_at: string
  finished_at: string
  total_duration_ms: number | null
  target_dir: string
  share_code: string
  slug: string
  unlock_points: number
  requires_confirmation: boolean
  organized: boolean
  can_retry: boolean
  message: string
  steps: TaskStepItem[]
  share_results: SingleShareTransferResult[]
}

export interface TaskListResponse {
  running_count: number
  queued_count: number
  items: TransferTaskState[]
}

export interface TransferHistoryRecord {
  id: string
  created_at: string
  source: 're0_manual' | 're0_subscribe' | 'share_link'
  title: string
  media_type: string
  media_identity: string
  slug: string
  share_code: string
  unlock_points: number
  target_dir: string
  status: 'success' | 'failed' | 'skipped'
  message: string
  organized: boolean
  task_id?: string
  total_duration_ms?: number | null
  steps?: TaskStepItem[]
}

export interface HistoryListResponse {
  total: number
  items: TransferHistoryRecord[]
}

export interface SubscribeSyncItemResult {
  subscribe_id: number | null
  name: string
  media_identity: string
  season: number | null
  status: 'transferred' | 'skipped' | 'no_match' | 'failed'
  slug: string
  share_code: string
  unlock_points: number
  target_dir: string
  detail: string
}

export interface SubscribeSyncRunResponse {
  checked: number
  transferred: number
  skipped: number
  failed: number
  circuit_broken: boolean
  message: string
  items: SubscribeSyncItemResult[]
}

export interface ConfigProbeResponse {
  p115: Record<string, unknown>
  re0: Record<string, unknown>
}

export interface PluginConfigForm {
  enabled: boolean
  notify: boolean
  sidebar_nav_enabled: boolean
  re0_base_url: string
  re0_cookie: string
  re0_enable_browser_unlock: boolean
  re0_request_timeout: number
  reuse_p115disk: boolean
  reuse_p115strmhelper: boolean
  p115disk_plugin_id: string
  p115strmhelper_plugin_id: string
  u115_cookie: string
  p115_request_interval: number
  default_target_dir: string
  auto_organize: boolean
  auto_subscribe_enabled: boolean
  auto_subscribe_cron: string
  auto_subscribe_on_added: boolean
  auto_max_points: number
  auto_batch_limit: number
  include_keywords: string
  exclude_keywords: string
  quality_priority: string
  onlyonce: boolean
}

export interface HostApiClient {
  get: <T = unknown>(url: string, config?: Record<string, unknown>) => Promise<T>
  post: <T = unknown>(
    url: string,
    data?: unknown,
    config?: Record<string, unknown>,
  ) => Promise<T>
}

export interface HostToast {
  success: (msg: string) => unknown
  info: (msg: string) => unknown
  warning: (msg: string) => unknown
  error: (msg: string) => unknown
}

export interface HostConfirmOptions {
  type?: 'info' | 'warn' | 'error'
  title?: string
  content?: string
  confirmText?: string
  cancelText?: string
  width?: string | number
}

export type HostConfirm = (options?: HostConfirmOptions) => Promise<boolean>
