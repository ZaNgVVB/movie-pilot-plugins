import type { ShareFileNode } from '../types/plugin'

export type ShareNodeKind = 'dir' | 'video' | 'subtitle' | 'other'

export interface ParsedEpisodeInfo {
  kind: ShareNodeKind
  isExtra: boolean
  season: number | null
  episodeStart: number | null
  episodeEnd: number | null
  episodeLabel: string
}

export interface EpisodeRangeParseResult {
  episodes: Set<number>
  invalidTokens: string[]
}

export interface DirectoryEpisodeSummary {
  videoCount: number
  mainVideoCount: number
  subtitleCount: number
  extraCount: number
  dirCount: number
  episodeNumbers: number[]
  minEpisode: number | null
  maxEpisode: number | null
  quickRanges: Array<{ label: string; expr: string }>
}

const VIDEO_EXTENSIONS = new Set([
  'mkv',
  'mp4',
  'avi',
  'mov',
  'wmv',
  'flv',
  'ts',
  'm2ts',
  'm4v',
  'webm',
  'rmvb',
  'mpg',
  'mpeg',
  'vob',
  'iso',
])

const SUBTITLE_EXTENSIONS = new Set([
  'srt',
  'ass',
  'ssa',
  'sub',
  'sup',
  'idx',
  'vtt',
  'smi',
  'lrc',
])

// 严格边界匹配花絮/特典/预告关键词，避免误伤包含 op/ed/sp/special 的英文正片名
const EXTRA_ASCII_PATTERN =
  /(?:^|[\s._\-\[\]()【】])(?:ncop\d*|nced\d*|op\d*|ed\d*|pv\d*|cm\d*|sp\d*|ova\d*|oad\d*|specials\d*|special[\s._-]?\d+|extras?\d*|bonus\d*|featurettes?\d*|trailers?\d*|teasers?\d*|previews?\d*|samples?\d*|making(?:\.?of)?|behind\.?the\.?scenes|deleted\.?scenes|interviews?\d*|menus?\d*)(?:$|[\s._\-\[\]()【】])/i

const EXTRA_CJK_PATTERN =
  /(?:花絮|预告|先导|特辑|特典|番外|彩蛋|宣传片|采访|访谈|幕后|删减|片花|总集篇|剧场版预览|纯享|无字OP|无字ED)/

// 常见分辨率、编码标准与声道数字（宽松匹配集号时排除）
const NON_EPISODE_TECH_NUMBERS = new Set([
  10, 8, 264, 265, 480, 576, 720, 1080, 1440, 2160, 4320,
])

function getExtension(name: string): string {
  const dotIdx = name.lastIndexOf('.')
  if (dotIdx <= 0 || dotIdx === name.length - 1) return ''
  return name.slice(dotIdx + 1).toLowerCase()
}

function stripExtension(name: string): string {
  const dotIdx = name.lastIndexOf('.')
  return dotIdx > 0 ? name.slice(0, dotIdx) : name
}

function formatEpisodeNumber(num: number): string {
  return num < 10 ? `0${num}` : String(num)
}

function buildEpisodeLabel(
  season: number | null,
  start: number | null,
  end: number | null,
): string {
  if (start === null) return ''
  const sPrefix = season !== null ? `S${formatEpisodeNumber(season)}` : ''
  const eStart = `E${formatEpisodeNumber(start)}`
  if (end !== null && end > start) {
    return `${sPrefix}${eStart}-E${formatEpisodeNumber(end)}`
  }
  return `${sPrefix}${eStart}`
}

function isLikelyYear(num: number): boolean {
  return num >= 1900 && num <= 2099
}

function isValidEpisodeRange(start: number, end: number | null): boolean {
  if (!Number.isInteger(start) || start < 0 || start > 5000) return false
  if (end !== null) {
    if (!Number.isInteger(end) || end < start || end > 5000) return false
    if (end - start > 500) return false
  }
  return true
}

/**
 * 识别单个分享文件/文件夹的类型、是否为花絮以及季/集号。
 */
export function inspectShareNode(node: ShareFileNode): ParsedEpisodeInfo {
  if (node.is_dir) {
    return {
      kind: 'dir',
      isExtra: false,
      season: null,
      episodeStart: null,
      episodeEnd: null,
      episodeLabel: '',
    }
  }

  const name = (node.name || '').trim()
  const ext = getExtension(name)
  const kind: ShareNodeKind = VIDEO_EXTENSIONS.has(ext)
    ? 'video'
    : SUBTITLE_EXTENSIONS.has(ext)
      ? 'subtitle'
      : 'other'

  const stem = stripExtension(name)
  const isExtra = EXTRA_ASCII_PATTERN.test(stem) || EXTRA_CJK_PATTERN.test(stem)

  if (kind === 'other') {
    return {
      kind,
      isExtra,
      season: null,
      episodeStart: null,
      episodeEnd: null,
      episodeLabel: '',
    }
  }

  let season: number | null = null
  let epStart: number | null = null
  let epEnd: number | null = null

  // 1. S01E05 / S01E05-E06 / S1.E05
  const seMatch = stem.match(
    /(?:^|[\s._\-\[\]()【】])S(\d{1,2})\s*[._\-]?\s*E(\d{1,4})(?:v\d)?(?:\s*[-~]\s*E?(\d{1,4}))?(?=$|[\s._\-\[\]()【】])/i,
  )
  if (seMatch) {
    const s = Number(seMatch[1])
    const e1 = Number(seMatch[2])
    const e2 = seMatch[3] ? Number(seMatch[3]) : null
    if (isValidEpisodeRange(e1, e2)) {
      season = s
      epStart = e1
      epEnd = e2
    }
  }

  // 2. 1x05 / 02x12-13
  if (epStart === null) {
    const xMatch = stem.match(
      /(?:^|[\s._\-\[\]()【】])(\d{1,2})x(\d{1,3})(?:\s*[-~]\s*(\d{1,3}))?(?=$|[\s._\-\[\]()【】])/i,
    )
    if (xMatch) {
      const s = Number(xMatch[1])
      const e1 = Number(xMatch[2])
      const e2 = xMatch[3] ? Number(xMatch[3]) : null
      if (isValidEpisodeRange(e1, e2)) {
        season = s
        epStart = e1
        epEnd = e2
      }
    }
  }

  // 3. 中文格式：第01集 / 第1-3集 / 第12话
  if (epStart === null) {
    const cjkMatch = stem.match(
      /第\s*(\d{1,4})\s*(?:[-~至到]\s*(\d{1,4})\s*)?[集话話回期]/,
    )
    if (cjkMatch) {
      const e1 = Number(cjkMatch[1])
      const e2 = cjkMatch[2] ? Number(cjkMatch[2]) : null
      if (isValidEpisodeRange(e1, e2)) {
        epStart = e1
        epEnd = e2
      }
    }
  }

  // 4. EP05 / Episode 05 / 独立 E05（排除 E-AC3 / E265）
  if (epStart === null) {
    const epMatch = stem.match(
      /(?:^|[\s._\-\[\]()【】])(?:EP|Episode)\s*[._\-]?\s*(\d{1,4})(?:v\d)?(?:\s*[-~]\s*(?:EP)?(\d{1,4}))?(?=$|[\s._\-\[\]()【】])/i,
    )
    if (epMatch) {
      const e1 = Number(epMatch[1])
      const e2 = epMatch[2] ? Number(epMatch[2]) : null
      if (isValidEpisodeRange(e1, e2)) {
        epStart = e1
        epEnd = e2
      }
    }
  }

  if (epStart === null) {
    const bareEMatch = stem.match(
      /(?:^|[\s._\-\[\]()【】])E(\d{1,4})(?:v\d)?(?:\s*[-~]\s*E?(\d{1,4}))?(?=$|[\s._\-\[\]()【】])/i,
    )
    if (bareEMatch) {
      const e1 = Number(bareEMatch[1])
      const e2 = bareEMatch[2] ? Number(bareEMatch[2]) : null
      if (isValidEpisodeRange(e1, e2) && !NON_EPISODE_TECH_NUMBERS.has(e1)) {
        epStart = e1
        epEnd = e2
      }
    }
  }

  // 5. 动漫横杠格式：" - 05 " / " - 12v2 ["
  if (epStart === null) {
    const dashMatch = stem.match(
      /\s-\s(\d{1,4})(?:v\d)?(?:\s*[-~]\s*(\d{1,4}))?(?=$|[\s._\-\[\]()【】])/,
    )
    if (dashMatch) {
      const e1 = Number(dashMatch[1])
      const e2 = dashMatch[2] ? Number(dashMatch[2]) : null
      if (
        isValidEpisodeRange(e1, e2) &&
        !isLikelyYear(e1) &&
        !NON_EPISODE_TECH_NUMBERS.has(e1)
      ) {
        epStart = e1
        epEnd = e2
      }
    }
  }

  // 6. 中括号纯集号："[05]" / "[12v2]" / "【08】"
  if (epStart === null) {
    const bracketRegex = /[\[\(【]\s*(\d{1,4})(?:v\d)?(?:\s*[-~]\s*(\d{1,4}))?\s*[\]\)】]/g
    let match: RegExpExecArray | null
    while ((match = bracketRegex.exec(stem)) !== null) {
      const e1 = Number(match[1])
      const e2 = match[2] ? Number(match[2]) : null
      if (
        isValidEpisodeRange(e1, e2) &&
        !isLikelyYear(e1) &&
        !NON_EPISODE_TECH_NUMBERS.has(e1)
      ) {
        epStart = e1
        epEnd = e2
        break
      }
    }
  }

  // 7. 纯数字文件名（如 "01.mkv", "12.ass", "01-02.mp4"）
  if (epStart === null) {
    const pureNumMatch = stem.trim().match(/^(\d{1,4})(?:\s*[-~]\s*(\d{1,4}))?$/)
    if (pureNumMatch) {
      const e1 = Number(pureNumMatch[1])
      const e2 = pureNumMatch[2] ? Number(pureNumMatch[2]) : null
      if (isValidEpisodeRange(e1, e2) && !isLikelyYear(e1)) {
        epStart = e1
        epEnd = e2
      }
    }
  }

  // 若上面没抽到季号，再尝试补一次单独季标（如 "Season 2" / "S02" / "第2季"）
  if (season === null && epStart !== null) {
    const seasonOnly = stem.match(
      /(?:(?:^|[\s._\-\[\]()【】])S0?(\d{1,2})(?=$|[\s._\-\[\]()【】])|Season\s*(\d{1,2})|第\s*(\d{1,2})\s*季)/i,
    )
    if (seasonOnly) {
      const rawSeason = seasonOnly[1] || seasonOnly[2] || seasonOnly[3]
      if (rawSeason) season = Number(rawSeason)
    }
  }

  return {
    kind,
    isExtra,
    season,
    episodeStart: epStart,
    episodeEnd: epEnd,
    episodeLabel: buildEpisodeLabel(season, epStart, epEnd),
  }
}

/**
 * 解析用户输入的剧集范围表达式（如 "1-12, 15, 20-24" / "E01-E06" / "15-" / "-5"）。
 */
export function parseEpisodeRangeExpression(
  input: string,
  bounds?: { min?: number | null; max?: number | null },
): EpisodeRangeParseResult {
  const episodes = new Set<number>()
  const invalidTokens: string[] = []
  const cleaned = (input || '')
    .replace(/[，、；;]/g, ',')
    .replace(/[～~至到]/g, '-')
    .replace(/第/g, '')
    .replace(/[集话話回期]/g, '')
    .trim()

  if (!cleaned) {
    return { episodes, invalidTokens }
  }

  // 支持逗号或空白分隔（先把 "-" 两侧空格消掉，避免 "1 - 12" 被空白拆断）
  const normalized = cleaned.replace(/\s*-\s*/g, '-')
  const tokens = normalized
    .split(/[\s,]+/)
    .map(t => t.trim())
    .filter(Boolean)

  const defaultMin = bounds?.min != null && bounds.min >= 0 ? bounds.min : 1
  const defaultMax = bounds?.max != null && bounds.max >= 0 ? bounds.max : null

  for (const rawToken of tokens) {
    const token = rawToken.replace(/^(?:EP|E)/i, '')
    if (/^\d{1,4}$/.test(token)) {
      episodes.add(Number(token))
      continue
    }

    const rangeMatch = token.match(/^(\d{1,4})?-(?:(?:EP|E))?(\d{1,4})?$/i)
    if (rangeMatch && (rangeMatch[1] || rangeMatch[2])) {
      const start = rangeMatch[1] ? Number(rangeMatch[1]) : defaultMin
      const end = rangeMatch[2] ? Number(rangeMatch[2]) : defaultMax
      if (end === null || Number.isNaN(start) || Number.isNaN(end)) {
        invalidTokens.push(rawToken)
        continue
      }
      const lo = Math.min(start, end)
      const hi = Math.max(start, end)
      if (hi - lo > 5000) {
        invalidTokens.push(rawToken)
        continue
      }
      for (let ep = lo; ep <= hi; ep += 1) {
        episodes.add(ep)
      }
      continue
    }

    invalidTokens.push(rawToken)
  }

  return { episodes, invalidTokens }
}

/**
 * 判断单个文件的集号（含多集文件）是否命中目标集号集合。
 */
export function nodeMatchesEpisodeSet(
  info: ParsedEpisodeInfo,
  targets: Set<number>,
): boolean {
  if (info.episodeStart === null || targets.size === 0) return false
  const end = info.episodeEnd ?? info.episodeStart
  for (let ep = info.episodeStart; ep <= end; ep += 1) {
    if (targets.has(ep)) return true
  }
  return false
}

/**
 * 汇总当前目录已加载项的剧集分布与快捷区间建议芯片。
 */
export function summarizeDirectoryEpisodes(
  items: ShareFileNode[],
  infoMap?: Map<string, ParsedEpisodeInfo>,
): DirectoryEpisodeSummary {
  let videoCount = 0
  let mainVideoCount = 0
  let subtitleCount = 0
  let extraCount = 0
  let dirCount = 0
  const episodeSet = new Set<number>()

  for (const node of items) {
    const info = infoMap?.get(node.file_id) ?? inspectShareNode(node)
    if (info.kind === 'dir') {
      dirCount += 1
      continue
    }
    if (info.isExtra) {
      extraCount += 1
    }
    if (info.kind === 'video') {
      videoCount += 1
      if (!info.isExtra) {
        mainVideoCount += 1
      }
    } else if (info.kind === 'subtitle') {
      subtitleCount += 1
    }

    if (
      !info.isExtra &&
      (info.kind === 'video' || info.kind === 'subtitle') &&
      info.episodeStart !== null
    ) {
      const end = info.episodeEnd ?? info.episodeStart
      for (let ep = info.episodeStart; ep <= end; ep += 1) {
        episodeSet.add(ep)
      }
    }
  }

  const episodeNumbers = Array.from(episodeSet).sort((a, b) => a - b)
  const minEpisode = episodeNumbers.length > 0 ? episodeNumbers[0] : null
  const maxEpisode =
    episodeNumbers.length > 0 ? episodeNumbers[episodeNumbers.length - 1] : null

  const quickRanges: Array<{ label: string; expr: string }> = []
  if (minEpisode !== null && maxEpisode !== null && episodeNumbers.length >= 2) {
    const span = maxEpisode - minEpisode + 1
    if (span <= 12) {
      const mid = Math.floor((minEpisode + maxEpisode) / 2)
      quickRanges.push(
        { label: `前半 (${minEpisode}-${mid})`, expr: `${minEpisode}-${mid}` },
        { label: `后半 (${mid + 1}-${maxEpisode})`, expr: `${mid + 1}-${maxEpisode}` },
      )
    } else {
      const step = span <= 30 ? 10 : span <= 60 ? 12 : span <= 120 ? 25 : 50
      let cur = minEpisode
      let chunks = 0
      while (cur <= maxEpisode && chunks < 4) {
        const end = Math.min(maxEpisode, cur + step - 1)
        quickRanges.push({ label: `${cur}-${end}`, expr: `${cur}-${end}` })
        cur = end + 1
        chunks += 1
      }
      if (cur <= maxEpisode) {
        quickRanges.push({ label: `${cur}-${maxEpisode}`, expr: `${cur}-${maxEpisode}` })
      }
    }
  }

  return {
    videoCount,
    mainVideoCount,
    subtitleCount,
    extraCount,
    dirCount,
    episodeNumbers,
    minEpisode,
    maxEpisode,
    quickRanges,
  }
}
