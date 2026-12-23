import type { HostApiClient } from '../types/plugin'

export interface ApiEnvelope<T> {
  success: boolean
  message: string
  data: T | null
}

function isEnvelope(value: unknown): value is ApiEnvelope<unknown> {
  if (!value || typeof value !== 'object') return false
  const record = value as Record<string, unknown>
  return 'success' in record && 'message' in record && 'data' in record
}

export function createPluginApi(
  api: HostApiClient | undefined,
  pluginId: string | undefined,
) {
  const resolvedId = (pluginId || 'Re0Transfer115').trim() || 'Re0Transfer115'

  const getClient = (): HostApiClient => {
    if (api && typeof api.get === 'function' && typeof api.post === 'function') {
      return api
    }
    const fallback = (window as unknown as { MoviePilotAPI?: HostApiClient }).MoviePilotAPI
    if (fallback) return fallback
    throw new Error('未检测到 MoviePilot 宿主 API 客户端')
  }

  const buildPath = (endpoint: string): string => {
    const clean = endpoint.replace(/^\/+/, '')
    return `plugin/${resolvedId}/${clean}`
  }

  const normalizeResponse = <T>(raw: unknown): ApiEnvelope<T> => {
    if (isEnvelope(raw)) {
      return {
        success: Boolean(raw.success),
        message: String(raw.message || ''),
        data: (raw.data as T | null) ?? null,
      }
    }
    return {
      success: true,
      message: '',
      data: raw as T,
    }
  }

  return {
    async get<T>(
      endpoint: string,
      params?: Record<string, string | number | boolean | undefined>,
    ): Promise<ApiEnvelope<T>> {
      const client = getClient()
      const raw = await client.get(buildPath(endpoint), params ? { params } : undefined)
      return normalizeResponse<T>(raw)
    },

    async post<T>(
      endpoint: string,
      payload?: unknown,
    ): Promise<ApiEnvelope<T>> {
      const client = getClient()
      const raw = await client.post(buildPath(endpoint), payload ?? {})
      return normalizeResponse<T>(raw)
    },
  }
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '-'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let val = bytes
  let idx = 0
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx += 1
  }
  return `${val.toFixed(val >= 100 || idx === 0 ? 0 : 2)} ${units[idx]}`
}
