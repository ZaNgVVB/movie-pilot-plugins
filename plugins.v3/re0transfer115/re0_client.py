"""re0.me 网页 Cookie 会话协议适配层。

职责：
1. 通过网页 Cookie 会话拉取 re0.me 搜索页、TMDB 详情页（`/tmdb/{movie|tv}/{tmdb_id}`）
   和 115 资源详情/解锁页（`/resource/115/{slug}`）。
2. 纯 Python 解析 Next.js App Router `__next_f` RSC 数据分片与 JSON 响应，不依赖脆弱的
   构建哈希或 Server Action ID。
3. 严格区分「未命中」「Cookie 失效」「站点风控/人机校验」——遇到 Cloudflare / Turnstile /
   验证码立即熔断并抛出明确异常，绝不尝试绕过反爬或死循环请求。
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlencode, urlsplit, urlunsplit

try:
    import httpx2 as _httpx
except ImportError:  # pragma: no cover - 离线测试环境回退标准 httpx
    import httpx as _httpx  # type: ignore[no-redef]

from .config import Re0TransferConfig
from .schemas import ParsedShareLink, Re0MediaItem, Re0ResourceItem
from .share_links import (
    extract_115_share_links,
    parse_single_share_link,
    sanitize_receive_code,
)


class Re0Error(Exception):
    """re0.me 协议层基础异常。"""


class Re0AuthError(Re0Error):
    """re0.me Cookie 未配置或登录态已失效。"""


class Re0ChallengeError(Re0Error):
    """触发 Cloudflare / 人机验证或频率风控，需立即熔断。"""


class Re0UnlockUnavailableError(Re0Error):
    """当前资源需要交互式解锁但运行环境未启用或不支持浏览器上下文。"""


@dataclass
class Re0UnlockOutcome:
    """re0.me 资源解锁结果。"""

    share_url: str
    already_owned: bool = False
    receive_code: str = ""


_NEXT_F_MARKER = "self.__next_f.push("
_NEXT_REDIRECT_PATTERN = re.compile(
    r"NEXT_REDIRECT;(?:replace|push);([^;\"'\\\s]+);(?:30[12378])?;?"
)
_SLUG_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
_RESOURCE_HREF_PATTERN = re.compile(r"^/resource/(?:115/)?([A-Za-z0-9_-]+)/?$")
_TMDB_LINK_PATTERN = re.compile(r"/tmdb/(movie|tv)/(\d+)")
_TMDB_QUERY_PREFIX_PATTERN = re.compile(
    r"^(?:(movie|tv)\s*[:：/]\s*)?(\d{2,10})$",
    re.IGNORECASE,
)

_EXTRACT_SHARE_URL_JS = r"""
() => {
    const parseValid = value => {
        if (!value || typeof value !== 'string') return null;
        try {
            const url = new URL(value.trim());
            const ok = ['http:', 'https:'].includes(url.protocol) &&
                /(^|\.)(115\.com|115cdn\.com|anxia\.com)$/i.test(url.hostname) &&
                /^\/s\/[^/\s]+\/?$/.test(url.pathname) && !url.username && !url.password;
            if (!ok) return null;
            const hasPwd = Boolean(
                url.searchParams.get('password') ||
                url.searchParams.get('pwd') ||
                url.searchParams.get('receive_code') ||
                url.searchParams.get('access_code') ||
                url.searchParams.get('code') ||
                /^#[A-Za-z0-9]{4}$/.test(url.hash || '')
            );
            return { url: url.toString(), hasPwd };
        } catch { return null; }
    };
    const candidates = [];
    for (const el of document.querySelectorAll('a[href], input, textarea')) {
        const value = el.tagName === 'A' ? el.href : el.value;
        const parsed = parseValid(value);
        if (parsed) candidates.push(parsed);
    }
    const text = document.body ? (document.body.innerText || '') : '';
    for (const value of text.match(/https?:\/\/[^\s<>"'\\]+/g) || []) {
        const parsed = parseValid(value);
        if (parsed) candidates.push(parsed);
    }
    const best = candidates.find(item => item.hasPwd) || candidates[0] || null;
    if (!best) return null;
    let code = '';
    if (!best.hasPwd && text) {
        const m = text.match(/(?:提取码|访问码|分享码|密码|Access\s*Code)\s*[:：=]?\s*([A-Za-z0-9]{4})\b/i);
        if (m) code = m[1];
    }
    return { url: best.url, code };
}
"""

_SCRIPT_STYLE_PATTERN = re.compile(
    r"<(?:script|style|noscript)\b[^>]*>.*?</(?:script|style|noscript)>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
_RSC_SPECIFIC_CODE_KEYS = (
    "access_code",
    "receive_code",
    "extract_code",
    "share_pwd",
    "passcode",
    "password",
    "pwd",
)
_RSC_SIBLING_CODE_KEYS = _RSC_SPECIFIC_CODE_KEYS + ("secret", "code")
_NON_CODE_KEYWORDS = frozenset({"true", "null", "none", "auto", "utf8", "html", "json", "text"})
_VISIBLE_CODE_PATTERN = re.compile(
    r"(?:提取码|访问码|分享码|密码|Access\s*Code)\s*[:：=]?\s*([A-Za-z0-9]{4})\b",
    re.IGNORECASE,
)


def _extract_code_from_dict(
    data: Dict[str, Any],
    keys: Tuple[str, ...],
) -> str:
    """从 RSC 字典对象中安全提取 4 位访问码，避免误命中布尔/占位词或状态码。"""
    for code_key in keys:
        raw_code = data.get(code_key)
        if isinstance(raw_code, bool) or raw_code is None:
            continue
        if isinstance(raw_code, int):
            if code_key == "code":
                continue
            text = str(raw_code)
        elif isinstance(raw_code, str):
            text = raw_code.strip()
        else:
            continue
        if re.fullmatch(r"[A-Za-z0-9]{4}", text) and text.lower() not in _NON_CODE_KEYWORDS:
            return text
    return ""


def _merge_parsed_candidates(
    candidates: List[ParsedShareLink],
) -> Optional[ParsedShareLink]:
    """合并同一资源页中提取的 115 链接，优先返回带合法访问码的链接。"""
    if not candidates:
        return None
    by_code: Dict[str, ParsedShareLink] = {}
    order: List[str] = []
    for item in candidates:
        if item.share_code not in by_code:
            order.append(item.share_code)
            by_code[item.share_code] = item
        elif not by_code[item.share_code].receive_code and item.receive_code:
            by_code[item.share_code] = item

    for share_code in order:
        if by_code[share_code].receive_code:
            return by_code[share_code]
    return by_code[order[0]]


def extract_share_link_from_resource_page(
    chunks: List[str],
    html_body: str = "",
) -> Optional[ParsedShareLink]:
    """从 re0.me 已解锁资源页的 RSC 分片与可视 HTML 中精确提取 115 链接与访问码。

    优先解析经 `json.JSONDecoder` 反转义的 Next.js RSC 对象树，避免原始 HTML 中的
    JSON 转义反斜杠（如 `?password=abcd\\"`）污染 `receive_code`，并精准配对同对象
    中的 `access_code` / `password` 字段。
    """
    candidates: List[ParsedShareLink] = []
    fallback_rsc_code = ""

    # 1. 结构化解析 Next.js RSC 对象树
    records = _parse_rsc_records(chunks)
    if records:
        unresolved = object()
        for record in records.values():
            stack: List[Any] = [record]
            while stack:
                current = stack.pop()
                if isinstance(current, list):
                    stack.extend(reversed(current))
                elif isinstance(current, dict):
                    resolved_dict = {
                        k: _resolve_rsc_ref(v, records, unresolved)
                        for k, v in current.items()
                    }
                    # 仅从强语义访问码键记录跨对象兜底，避免无关对象的 code 字段误触发
                    if not fallback_rsc_code:
                        fallback_rsc_code = _extract_code_from_dict(
                            resolved_dict, _RSC_SPECIFIC_CODE_KEYS
                        )

                    sibling_code = _extract_code_from_dict(
                        resolved_dict, _RSC_SIBLING_CODE_KEYS
                    )
                    for val in resolved_dict.values():
                        if isinstance(val, str) and "http" in val:
                            parsed = parse_single_share_link(val)
                            if parsed:
                                if not parsed.receive_code and sibling_code:
                                    parsed = (
                                        parse_single_share_link(val, receive_code=sibling_code)
                                        or parsed
                                    )
                                candidates.append(parsed)
                    stack.extend(reversed(list(current.values())))

    # 2. 在已反转义的 RSC 文本流中兜底提取（无 JSON 反斜杠残留）
    if chunks:
        chunk_links, _ = extract_115_share_links("\n".join(chunks))
        candidates.extend(chunk_links)

    # 3. 仅对去除 <script>/<style> 后的 HTML 可视结构提取，避免扫到 JS 源码或转义串
    if html_body:
        stripped_html = _SCRIPT_STYLE_PATTERN.sub(" ", html_body)
        unescaped_html = html_lib.unescape(stripped_html)
        html_links, _ = extract_115_share_links(unescaped_html)
        candidates.extend(html_links)

        best = _merge_parsed_candidates(candidates)
        if best and not best.receive_code:
            visible_text = _HTML_TAG_PATTERN.sub(" ", unescaped_html)
            vis_match = _VISIBLE_CODE_PATTERN.search(visible_text)
            if vis_match:
                vis_code = sanitize_receive_code(vis_match.group(1))
                if vis_code:
                    return parse_single_share_link(best.normalized_url, receive_code=vis_code) or best

    best = _merge_parsed_candidates(candidates)
    if best and not best.receive_code and fallback_rsc_code:
        return parse_single_share_link(best.normalized_url, receive_code=fallback_rsc_code) or best
    return best


def _redact_secret_text(text: str, secret: str) -> str:
    """确保异常文案中绝不包含用户 Cookie 原文。"""
    msg = (text or "").strip()
    if not msg:
        return ""
    clean_secret = (secret or "").strip()
    if clean_secret:
        msg = msg.replace(clean_secret, "***")
        for pair in clean_secret.split(";"):
            if "=" in pair:
                val = pair.split("=", 1)[1].strip()
                if len(val) >= 6:
                    msg = msg.replace(val, "***")
    return msg[:300]


def _is_navigation_destroyed_error(exc: Exception) -> bool:
    msg = str(exc)
    return (
        "Execution context was destroyed" in msg
        or "Cannot find context with specified id" in msg
    )


_CF_SIGNALS = (
    "just a moment...",
    "cf-turnstile",
    "challenges.cloudflare.com",
    "attention required! | cloudflare",
    "verify you are human",
    "checking if the site connection is secure",
)
_LOGIN_SIGNALS = (
    "/login",
    "请先登录",
    "登录后查看",
    "未登录",
    "sign in to continue",
)


def extract_resource_slug(href: str) -> Optional[str]:
    """从 `/resource/115/{slug}` 或完整 URL 中提取合法资源 slug。"""
    if not href or not isinstance(href, str):
        return None
    try:
        parsed = urlsplit(href.strip())
    except ValueError:
        return None
    if parsed.scheme and parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.netloc and parsed.hostname not in ("re0.me", "www.re0.me", "hdhive.com"):
        return None
    match = _RESOURCE_HREF_PATTERN.match(parsed.path or "")
    return match.group(1) if match else None


def extract_next_f_chunks_from_html(html: str) -> List[str]:
    """从 Next.js SSR HTML 中使用 JSONDecoder 精确提取所有 `self.__next_f.push([1, "..."])` 分片。

    避免非贪婪正则在 JSON 字符串内遇到 `])` 时提前截断丢弃分片。
    """
    if not html:
        return []
    decoder = json.JSONDecoder()
    chunks: List[str] = []
    pos = 0
    marker_len = len(_NEXT_F_MARKER)
    total_len = len(html)

    while True:
        idx = html.find(_NEXT_F_MARKER, pos)
        if idx == -1:
            break
        start = idx + marker_len
        while start < total_len and html[start].isspace():
            start += 1
        try:
            payload, end_idx = decoder.raw_decode(html, start)
        except ValueError:
            pos = start + 1
            continue
        pos = end_idx
        if (
            isinstance(payload, list)
            and len(payload) >= 2
            and payload[0] == 1
            and isinstance(payload[1], str)
        ):
            chunks.append(payload[1])
    return chunks


def extract_next_redirect_target(chunks: List[str], raw_body: str = "") -> Optional[str]:
    """从 Next.js RSC 流或页面分片中提取 `NEXT_REDIRECT` 软跳转目标路径。"""
    for source in ("\n".join(chunks), raw_body or ""):
        if not source or "NEXT_REDIRECT;" not in source:
            continue
        match = _NEXT_REDIRECT_PATTERN.search(source)
        if match:
            target = match.group(1).strip()
            if target:
                return target
    return None


def _parse_rsc_records(chunks: List[str]) -> Dict[str, Any]:
    """将 Next.js RSC Flight 行流解析为 `{hex_id: parsed_json}` 索引。"""
    records: Dict[str, Any] = {}
    for line in "".join(chunks).splitlines():
        key, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[0-9a-fA-F]+", key):
            continue
        try:
            records[key] = json.loads(value)
        except (ValueError, TypeError):
            continue
    return records


def _resolve_rsc_ref(
    value: Any,
    records: Dict[str, Any],
    unresolved: object,
    seen: Optional[Set[str]] = None,
) -> Any:
    """递归解析 Flight `$hex` 引用并防止循环引用。"""
    if isinstance(value, str) and re.fullmatch(r"\$[0-9a-fA-F]+", value):
        ref_key = value[1:]
        visited = seen or set()
        if ref_key in records and ref_key not in visited:
            return _resolve_rsc_ref(records[ref_key], records, unresolved, visited | {ref_key})
        return unresolved
    return value


def _normalize_resource_row(row: Any) -> Optional[Re0ResourceItem]:
    """把 re0.me 原始资源行规范化为 `Re0ResourceItem`（只保留 115 网盘资源）。"""
    if not isinstance(row, dict):
        return None
    website = row.get("website") or row.get("pan_type")
    if website is not None and str(website) != "115":
        return None

    href = row.get("href")
    slug = extract_resource_slug(href) if isinstance(href, str) else None
    if not slug:
        raw_slug = row.get("slug")
        if isinstance(raw_slug, str) and _SLUG_PATTERN.fullmatch(raw_slug):
            slug = raw_slug
            href = f"/resource/115/{slug}"
        else:
            return None

    user_raw = row.get("user")
    if isinstance(user_raw, dict):
        username = str(user_raw.get("nickname") or user_raw.get("username") or "").strip()
    else:
        username = str(user_raw or "").strip()

    raw_points = row.get("unlock_points")
    if raw_points is None:
        raw_points = row.get("points", 0)
    try:
        points = max(0, int(raw_points))
    except (TypeError, ValueError):
        points = 0

    resolutions = row.get("video_resolution")
    if isinstance(resolutions, list):
        res_list = [str(v).strip() for v in resolutions if str(v).strip()]
        res_text = " / ".join(res_list)
    else:
        res_text = str(row.get("resolution") or resolutions or "").strip()
        res_list = [res_text] if res_text else []

    is_unlocked = bool(row.get("is_unlocked"))
    validate_status = str(row.get("validate_status") or "").strip()

    tags: List[str] = []
    if isinstance(row.get("tags"), list):
        tags.extend(str(t).strip() for t in row["tags"] if str(t).strip())
    if row.get("is_official") and "官组" not in tags:
        tags.append("官组")
    if is_unlocked and "已解锁" not in tags:
        tags.append("已解锁")
    elif points == 0 and "免费" not in tags:
        tags.append("免费")

    raw_remark = str(row.get("remark") or "").strip()
    raw_title = str(row.get("title") or "").strip()
    if raw_remark and raw_title and raw_title not in raw_remark:
        title = f"{raw_title} · {raw_remark}"
    else:
        title = raw_remark or raw_title or "未命名 115 资源"
    size = str(row.get("share_size") or row.get("size") or "").strip()
    posted_at = str(row.get("submitted_at") or row.get("posted_at") or row.get("created_at") or "").strip()
    source_list = (
        [str(v).strip() for v in row["source"] if str(v).strip()]
        if isinstance(row.get("source"), list)
        else []
    )
    sub_lang = (
        [str(v).strip() for v in row["subtitle_language"] if str(v).strip()]
        if isinstance(row.get("subtitle_language"), list)
        else []
    )
    sub_type = (
        [str(v).strip() for v in row["subtitle_type"] if str(v).strip()]
        if isinstance(row.get("subtitle_type"), list)
        else []
    )

    return Re0ResourceItem(
        slug=slug,
        href=str(href or f"/resource/{slug}"),
        title=title,
        user=username,
        posted_at=posted_at,
        size=size,
        resolution=res_text,
        video_resolution=res_list,
        source=source_list,
        subtitle_language=sub_lang,
        subtitle_type=sub_type,
        tags=tags,
        is_free=(points == 0 or is_unlocked),
        is_unlocked=is_unlocked,
        unlock_points=0 if is_unlocked else points,
        validate_status=validate_status,
    )


def parse_resources_from_json(body: Any) -> List[Re0ResourceItem]:
    """从 JSON 响应体中提取并去重 115 资源条目。"""
    rows_raw: Any = None
    if isinstance(body, list):
        rows_raw = body
    elif isinstance(body, dict):
        if isinstance(body.get("data"), list):
            rows_raw = body["data"]
        elif isinstance(body.get("data"), dict):
            nested = body["data"]
            rows_raw = nested.get("115") or nested.get("items") or nested.get("resources")
        elif isinstance(body.get("115"), list):
            rows_raw = body["115"]
    if not isinstance(rows_raw, list):
        return []

    by_slug: Dict[str, Re0ResourceItem] = {}
    for row in rows_raw:
        item = _normalize_resource_row(row)
        if item:
            by_slug[item.slug] = item
    return list(by_slug.values())


def parse_resources_from_rsc_chunks(chunks: List[str]) -> Optional[List[Re0ResourceItem]]:
    """从 re0.me 页面 RSC 分片提取 `groupData['115']` 资源列表。

    若页面不包含可识别的 `groupData` 分组，返回 `None`（区别于存在分组但 115 列表为空 `[]`）。
    """
    records = _parse_rsc_records(chunks)
    if not records:
        return None
    unresolved = object()

    groups: List[Dict[str, Any]] = []
    for record in records.values():
        stack: List[Any] = [record]
        while stack:
            current = stack.pop()
            if isinstance(current, list):
                stack.extend(reversed(current))
            elif isinstance(current, dict):
                if "groupData" in current:
                    group = _resolve_rsc_ref(current["groupData"], records, unresolved)
                    if group is unresolved:
                        return None
                    if isinstance(group, dict):
                        groups.append(group)
                stack.extend(reversed(list(current.values())))

    if not groups:
        return None

    collected: List[Dict[str, Any]] = []
    for group in groups:
        rows = _resolve_rsc_ref(group.get("115", []), records, unresolved)
        if rows is unresolved or not isinstance(rows, list):
            return None
        for raw_row in rows:
            row = _resolve_rsc_ref(raw_row, records, unresolved)
            if row is unresolved:
                return None
            if not isinstance(row, dict):
                continue
            resolved_row = {
                key: _resolve_rsc_ref(val, records, unresolved)
                for key, val in row.items()
            }
            website = resolved_row.get("website")
            if website is not None and website is not unresolved and str(website) != "115":
                continue
            if any(val is unresolved for val in resolved_row.values()):
                return None
            collected.append(resolved_row)

    return parse_resources_from_json({"data": collected})


_DEFAULT_TMDB_IMAGE_DOMAIN = "image.tmdb.org"
_TMDB_IMAGE_HOSTS = frozenset({"image.tmdb.org", "images.tmdb.org"})


def _clean_image_domain(raw_domain: Any) -> str:
    """规范化 TMDB 图片域名配置，去除协议头与末尾斜杠。"""
    text = str(raw_domain or "").strip()
    if not text:
        return _DEFAULT_TMDB_IMAGE_DOMAIN
    if "://" in text:
        parsed = urlsplit(text)
        host = (parsed.netloc or "").strip().rstrip("/")
        return host or _DEFAULT_TMDB_IMAGE_DOMAIN
    return text.strip("/").split("/", 1)[0] or _DEFAULT_TMDB_IMAGE_DOMAIN


def resolve_mp_image_settings() -> Tuple[str, bool]:
    """读取 MoviePilot 宿主 `TMDB_IMAGE_DOMAIN` 与 `GLOBAL_IMAGE_CACHE` 设置。"""
    domain = _DEFAULT_TMDB_IMAGE_DOMAIN
    global_cache = False
    for module_name in ("app.sdk.config", "app.core.config"):
        try:
            mod = __import__(module_name, fromlist=["settings"])
            mp_settings = getattr(mod, "settings", None)
            if mp_settings is None:
                continue
            raw_domain = getattr(mp_settings, "TMDB_IMAGE_DOMAIN", None)
            if raw_domain:
                domain = _clean_image_domain(raw_domain)
            raw_cache = getattr(mp_settings, "GLOBAL_IMAGE_CACHE", None)
            if raw_cache is not None:
                global_cache = bool(raw_cache)
            if raw_domain is not None or raw_cache is not None:
                break
        except Exception:
            continue
    return domain, global_cache


def normalize_poster_url(
    poster: Any,
    *,
    tmdb_image_domain: Optional[str] = None,
    size: str = "w342",
) -> str:
    """规范化影片海报 URL，适配 MoviePilot 宿主 `TMDB_IMAGE_DOMAIN`。"""
    raw = str(poster or "").strip()
    if not raw:
        return ""
    domain = (
        _clean_image_domain(tmdb_image_domain)
        if tmdb_image_domain is not None
        else resolve_mp_image_settings()[0]
    )
    if raw.startswith("//"):
        raw = f"https:{raw}"
    if raw.startswith("/t/p/"):
        return f"https://{domain}{raw}"
    if raw.startswith("/"):
        return f"https://{domain}/t/p/{size}{raw}"

    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw

    if parsed.scheme.lower() in ("http", "https") and parsed.hostname:
        if parsed.hostname.lower() in _TMDB_IMAGE_HOSTS:
            return urlunsplit(("https", domain, parsed.path, parsed.query, ""))
    return raw


def _normalize_media_item(
    obj: Dict[str, Any],
    *,
    tmdb_image_domain: Optional[str] = None,
) -> Optional[Re0MediaItem]:
    """将搜索结果对象规范化为 `Re0MediaItem`。"""
    raw_id = obj.get("tmdb_id") if obj.get("tmdb_id") is not None else obj.get("id")
    if raw_id is None or not str(raw_id).isdigit():
        return None
    title = str(obj.get("title") or obj.get("name") or "").strip()
    if not title:
        return None
    raw_type = str(obj.get("media_type") or obj.get("type") or "").strip().lower()
    if raw_type in ("tv", "series", "电视剧", "剧集"):
        mtype: str = "tv"
    elif raw_type in ("movie", "film", "电影"):
        mtype = "movie"
    else:
        mtype = "tv" if obj.get("first_air_date") or obj.get("name") and not obj.get("title") else "movie"

    release_date = str(
        obj.get("year")
        or obj.get("release_date")
        or obj.get("first_air_date")
        or ""
    ).strip()
    year = release_date[:4] if len(release_date) >= 4 and release_date[:4].isdigit() else ""
    raw_poster = obj.get("poster_path") or obj.get("poster") or obj.get("cover") or ""
    poster = normalize_poster_url(raw_poster, tmdb_image_domain=tmdb_image_domain)
    original_title = str(obj.get("original_title") or obj.get("original_name") or "").strip()
    overview = str(obj.get("overview") or "").strip()

    return Re0MediaItem(
        tmdb_id=str(raw_id),
        media_type=mtype,  # type: ignore[arg-type]
        media_source="themoviedb",
        title=title,
        original_title=original_title,
        year=year,
        poster=poster,
        overview=overview,
        source_hint="re0",
    )


def _media_richness_score(item: Re0MediaItem) -> Tuple[int, int, int, int]:
    """评估同一 TMDB 条目多候选对象的信息完整度，优先保留带海报与简介的主对象。"""
    return (
        1 if item.poster else 0,
        1 if item.overview else 0,
        1 if item.original_title else 0,
        1 if item.year else 0,
    )


def parse_detail_media_from_rsc_chunks(
    chunks: List[str],
    *,
    media_type: str,
    tmdb_id: str | int,
    tmdb_image_domain: Optional[str] = None,
) -> Optional[Re0MediaItem]:
    """从 re0.me 作品详情页 RSC 分片中零额外请求提取目标 TMDB 影视元数据（海报/片名/简介）。

    仅匹配 `tmdb_id` 精确一致的对象，避免误命中页面导航/榜单中的其他影视条目。
    """
    records = _parse_rsc_records(chunks)
    if not records:
        return None

    target_tid = str(tmdb_id or "").strip()
    target_type = str(media_type or "").strip().lower()
    if not target_tid.isdigit() or target_type not in ("movie", "tv"):
        return None

    domain = (
        _clean_image_domain(tmdb_image_domain)
        if tmdb_image_domain is not None
        else resolve_mp_image_settings()[0]
    )
    unresolved = object()
    best: Optional[Re0MediaItem] = None

    for record in records.values():
        stack: List[Any] = [record]
        while stack:
            current = stack.pop()
            if isinstance(current, list):
                stack.extend(reversed(current))
            elif isinstance(current, dict):
                raw_tmdb = current.get("tmdb_id")
                resolved_tmdb = _resolve_rsc_ref(raw_tmdb, records, unresolved)
                if resolved_tmdb is not unresolved and str(resolved_tmdb or "").strip() == target_tid:
                    if "title" in current or "name" in current:
                        resolved = {
                            k: _resolve_rsc_ref(v, records, unresolved)
                            for k, v in current.items()
                        }
                        # 仅忽略未解析的子字段，允许主对象其他非必要字段为占位引用
                        cleaned = {k: v for k, v in resolved.items() if v is not unresolved}
                        item = _normalize_media_item(cleaned, tmdb_image_domain=domain)
                        if item and item.tmdb_id == target_tid:
                            raw_item_type = str(cleaned.get("media_type") or cleaned.get("type") or "").strip().lower()
                            if raw_item_type in ("movie", "film", "电影") and target_type != "movie":
                                pass
                            elif raw_item_type in ("tv", "series", "电视剧", "剧集") and target_type != "tv":
                                pass
                            else:
                                item.media_type = target_type  # type: ignore[assignment]
                                if best is None:
                                    best = item
                                else:
                                    if _media_richness_score(item) > _media_richness_score(best):
                                        merged = item.model_copy()
                                        if not merged.poster and best.poster:
                                            merged.poster = best.poster
                                        if not merged.overview and best.overview:
                                            merged.overview = best.overview
                                        if not merged.original_title and best.original_title:
                                            merged.original_title = best.original_title
                                        if not merged.year and best.year:
                                            merged.year = best.year
                                        best = merged
                                    else:
                                        if not best.poster and item.poster:
                                            best.poster = item.poster
                                        if not best.overview and item.overview:
                                            best.overview = item.overview
                                        if not best.original_title and item.original_title:
                                            best.original_title = item.original_title
                                        if not best.year and item.year:
                                            best.year = item.year
                stack.extend(reversed(list(current.values())))

    return best


def parse_search_media_from_rsc_chunks(
    chunks: List[str],
    *,
    tmdb_image_domain: Optional[str] = None,
) -> List[Re0MediaItem]:
    """从 re0.me 搜索页 RSC 分片中提取影视条目列表。"""
    records = _parse_rsc_records(chunks)
    if not records:
        return []

    domain = (
        _clean_image_domain(tmdb_image_domain)
        if tmdb_image_domain is not None
        else resolve_mp_image_settings()[0]
    )
    unresolved = object()
    found: Dict[Tuple[str, str], Re0MediaItem] = {}

    for record in records.values():
        stack: List[Any] = [record]
        while stack:
            current = stack.pop()
            if isinstance(current, list):
                stack.extend(reversed(current))
            elif isinstance(current, dict):
                # 识别常见的搜索结果字段集合
                has_media_keys = ("tmdb_id" in current or "id" in current) and (
                    "title" in current or "name" in current
                )
                looks_like_tmdb = any(
                    key in current
                    for key in (
                        "tmdb_id",
                        "media_type",
                        "poster_path",
                        "release_date",
                        "first_air_date",
                        "vote_average",
                    )
                )
                if has_media_keys and looks_like_tmdb:
                    resolved = {
                        k: _resolve_rsc_ref(v, records, unresolved)
                        for k, v in current.items()
                    }
                    if not any(v is unresolved for v in resolved.values()):
                        item = _normalize_media_item(resolved, tmdb_image_domain=domain)
                        if item:
                            found[(item.media_type, item.tmdb_id)] = item
                stack.extend(reversed(list(current.values())))

    return list(found.values())


def parse_direct_tmdb_query(query: str, search_type: str = "multi") -> List[Re0MediaItem]:
    """若用户输入的是纯 TMDB ID（或 `movie:123` / `tv:123`），直接构造直查条目。"""
    text = (query or "").strip()
    match = _TMDB_QUERY_PREFIX_PATTERN.match(text)
    if not match:
        return []
    prefix_type, tmdb_id = match.group(1), match.group(2)
    stype = (search_type or "multi").strip().lower()
    if prefix_type:
        types = [prefix_type.lower()]
    elif stype in ("movie", "movie_tmdb_id"):
        types = ["movie"]
    elif stype in ("tv", "tv_tmdb_id"):
        types = ["tv"]
    else:
        types = ["movie", "tv"]

    return [
        Re0MediaItem(
            tmdb_id=tmdb_id,
            media_type=mtype,  # type: ignore[arg-type]
            title=f"TMDB {mtype.upper()} #{tmdb_id}",
            source_hint="tmdb_id",
        )
        for mtype in types
    ]


def detect_challenge_or_auth_error(
    status_code: int,
    headers: Dict[str, str],
    body_text: str,
    final_url: str = "",
) -> None:
    """检查响应是否命中 Cloudflare/人机校验或登录重定向。"""
    lower_headers = {k.lower(): str(v).lower() for k, v in (headers or {}).items()}
    lower_body = (body_text or "")[:12000].lower()
    lower_url = (final_url or "").lower()

    if (
        lower_headers.get("cf-mitigated") == "challenge"
        or (status_code in (403, 429, 503) and any(sig in lower_body for sig in _CF_SIGNALS))
        or any(sig in lower_body for sig in _CF_SIGNALS[:4])
    ):
        raise Re0ChallengeError(
            "re0.me 触发 Cloudflare/人机校验或频率限制，已自动熔断保护（请稍后在浏览器刷新会话后更新 Cookie）"
        )

    if status_code == 401:
        raise Re0AuthError("re0.me 返回 401 未认证，请检查或更新 re0.me 网页 Cookie")

    location = lower_headers.get("location", "")
    if "/login" in location or urlsplit(lower_url).path.rstrip("/") == "/login":
        raise Re0AuthError("re0.me 登录态已失效（已跳转登录页），请更新 re0.me 网页 Cookie")

    # 200 页面且完全缺少 next_f 资源分组，但明确出现登录表单提示
    if status_code == 200 and not extract_next_f_chunks_from_html(body_text):
        if any(sig in lower_body for sig in _LOGIN_SIGNALS[1:]):
            raise Re0AuthError("re0.me 页面提示需要登录，请检查 re0.me 网页 Cookie")


class Re0WebClient:
    """面向 re0.me 网页 Cookie 会话的只读查询与受控解锁客户端。"""

    CIRCUIT_COOLDOWN_SECONDS = 900  # 触发风控后默认熔断 15 分钟

    def __init__(
        self,
        config: Re0TransferConfig,
        *,
        http_client_factory: Optional[Callable[[], Any]] = None,
        browser_context_launcher: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._config = config
        self._http_client_factory = http_client_factory
        self._browser_context_launcher = browser_context_launcher
        self._circuit_open_until: float = 0.0
        self._circuit_reason: str = ""

    def update_config(self, config: Re0TransferConfig) -> None:
        """热更新配置；若更新了 Cookie 或域名则自动重置熔断状态。"""
        if (
            config.re0_cookie != self._config.re0_cookie
            or config.normalized_base_url() != self._config.normalized_base_url()
        ):
            self.reset_circuit()
        self._config = config

    def reset_circuit(self) -> None:
        """手动重置风控熔断器。"""
        self._circuit_open_until = 0.0
        self._circuit_reason = ""

    @property
    def circuit_open(self) -> bool:
        """当前是否处于熔断保护期。"""
        if self._circuit_open_until <= 0:
            return False
        if time.monotonic() >= self._circuit_open_until:
            self.reset_circuit()
            return False
        return True

    @property
    def circuit_reason(self) -> str:
        """返回熔断原因说明。"""
        return self._circuit_reason if self.circuit_open else ""

    def _trip_circuit(self, reason: str) -> None:
        self._circuit_open_until = time.monotonic() + self.CIRCUIT_COOLDOWN_SECONDS
        self._circuit_reason = reason

    def _ensure_ready(self, require_cookie: bool = True) -> None:
        if self.circuit_open:
            raise Re0ChallengeError(self._circuit_reason or "re0.me 当前处于风控熔断保护期")
        if require_cookie and not (self._config.re0_cookie or "").strip():
            raise Re0AuthError("尚未配置 re0.me 网页 Cookie，请在插件设置中填写后重试")

    def _build_headers(self, *, rsc: bool = False) -> Dict[str, str]:
        headers: Dict[str, str] = {
            "User-Agent": self._config.re0_user_agent,
            "Accept": "text/x-component" if rsc else "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": f"{self._config.normalized_base_url()}/",
        }
        cookie = (self._config.re0_cookie or "").strip()
        if cookie:
            headers["Cookie"] = cookie
        if rsc:
            headers["RSC"] = "1"
        return headers

    @staticmethod
    def _resolve_mp_proxy() -> Optional[str]:
        """读取 MoviePilot 全局代理配置（若已配置），避免国内网络环境直连超时。"""
        try:
            from app.sdk.config import settings

            proxy = getattr(settings, "PROXY", None)
            if isinstance(proxy, str) and proxy.strip():
                return proxy.strip()
            if isinstance(proxy, dict):
                return str(proxy.get("https") or proxy.get("http") or "").strip() or None
        except Exception:
            return None
        return None

    def _create_http_client(self) -> Any:
        if self._http_client_factory is not None:
            return self._http_client_factory()
        kwargs: Dict[str, Any] = {
            "timeout": self._config.re0_request_timeout,
            "follow_redirects": True,
        }
        proxy = self._resolve_mp_proxy()
        if proxy:
            kwargs["proxy"] = proxy
        try:
            return _httpx.Client(**kwargs)
        except TypeError:
            kwargs.pop("proxy", None)
            return _httpx.Client(**kwargs)

    def _resolve_url(self, target: str) -> str:
        """将相对路径规范化为完整 re0.me URL。"""
        raw = (target or "").strip()
        if raw.startswith(("http://", "https://")):
            return raw
        if not raw.startswith("/"):
            raw = f"/{raw}"
        return f"{self._config.normalized_base_url()}{raw}"

    def _http_get_with_next_redirects(
        self,
        url: str,
        *,
        rsc: bool = False,
        max_hops: int = 4,
    ) -> Tuple[int, Dict[str, str], str, str, List[str]]:
        """执行 GET 请求并自动跟进 Next.js App Router 流式 `NEXT_REDIRECT` 软跳转。"""
        current_url = url
        visited: Set[str] = set()

        for _ in range(max(1, max_hops)):
            visited.add(current_url)
            status, headers, body, final_url = self._http_get(current_url, rsc=rsc)
            detect_challenge_or_auth_error(status, headers, body, final_url)
            chunks = [body] if rsc else extract_next_f_chunks_from_html(body)
            redirect_target = extract_next_redirect_target(chunks, body)
            if not redirect_target:
                return status, headers, body, final_url, chunks

            # 软跳转若直接指向 115 分享链接，交给调用方消费；若指向登录页则报错
            if parse_single_share_link(redirect_target):
                return status, headers, body, redirect_target, chunks
            if "/login" in redirect_target.lower():
                raise Re0AuthError("re0.me 登录态已失效（页面软跳转登录页），请更新 re0.me 网页 Cookie")

            next_url = self._resolve_url(redirect_target)
            if next_url in visited:
                return status, headers, body, final_url, chunks
            current_url = next_url

        return status, headers, body, final_url, chunks

    def _http_get(
        self,
        url: str,
        *,
        rsc: bool = False,
        follow_redirects: bool = True,
    ) -> Tuple[int, Dict[str, str], str, str]:
        """执行单次受控 GET 请求，并返回 `(status_code, headers, text, final_url)`。"""
        try:
            with self._create_http_client() as client:
                kwargs: Dict[str, Any] = {"headers": self._build_headers(rsc=rsc)}
                if not follow_redirects:
                    kwargs["follow_redirects"] = False
                resp = client.get(url, **kwargs)
                headers = {str(k): str(v) for k, v in resp.headers.items()}
                final_url = str(getattr(resp, "url", url))
                return int(resp.status_code), headers, resp.text or "", final_url
        except Re0Error:
            raise
        except Exception as exc:
            raise Re0Error(f"请求 re0.me 失败：{type(exc).__name__}") from exc

    def search_media(
        self,
        query: str,
        search_type: str = "multi",
        page: int = 1,
    ) -> List[Re0MediaItem]:
        """在 re0.me 网页端按关键词或 TMDB ID 检索影视条目。"""
        text = (query or "").strip()
        if not text:
            return []

        direct_items = parse_direct_tmdb_query(text, search_type=search_type)
        if direct_items:
            return direct_items

        self._ensure_ready(require_cookie=False)
        stype = search_type if search_type in ("multi", "movie", "tv", "movie_tmdb_id", "tv_tmdb_id") else "multi"
        params = urlencode({"query": text, "type": stype, "page": max(1, int(page))})
        url = f"{self._config.normalized_base_url()}/search?{params}"

        try:
            status, headers, body, final_url = self._http_get(url, rsc=False)
            detect_challenge_or_auth_error(status, headers, body, final_url)
        except Re0ChallengeError as exc:
            self._trip_circuit(str(exc))
            raise

        if status >= 400:
            raise Re0Error(f"re0.me 搜索返回异常状态码 HTTP {status}")

        chunks = extract_next_f_chunks_from_html(body)
        items = parse_search_media_from_rsc_chunks(chunks)
        if items:
            return items

        # 若首屏 HTML 未内联搜索结果，尝试一次 Next.js RSC 请求读取同路径 Flight 流
        try:
            rsc_status, rsc_headers, rsc_body, rsc_url = self._http_get(url, rsc=True)
            detect_challenge_or_auth_error(rsc_status, rsc_headers, rsc_body, rsc_url)
            if rsc_status == 200 and rsc_body:
                items = parse_search_media_from_rsc_chunks([rsc_body])
                if items:
                    return items
        except Re0ChallengeError as exc:
            self._trip_circuit(str(exc))
            raise
        except Re0AuthError:
            raise
        except Re0Error:
            pass

        return []

    def get_resources_with_media(
        self,
        media_type: str,
        tmdb_id: str | int,
    ) -> Tuple[List[Re0ResourceItem], Optional[Re0MediaItem]]:
        """拉取指定 TMDB 作品的 115 资源列表，并零额外请求提取页面内影视元数据。"""
        mtype = str(media_type or "").strip().lower()
        tid = str(tmdb_id or "").strip()
        if mtype not in ("movie", "tv") or not tid.isdigit():
            raise Re0Error("查询 re0.me 资源需要有效的 media_type (movie/tv) 和数字 TMDB ID")

        self._ensure_ready(require_cookie=True)
        url = f"{self._config.normalized_base_url()}/tmdb/{mtype}/{tid}"

        try:
            status, headers, body, final_url, chunks = self._http_get_with_next_redirects(
                url, rsc=False
            )
        except Re0ChallengeError as exc:
            self._trip_circuit(str(exc))
            raise

        if status == 404:
            return [], None
        if status >= 400:
            raise Re0Error(f"re0.me 条目页返回异常状态码 HTTP {status}")

        detail_media = parse_detail_media_from_rsc_chunks(
            chunks,
            media_type=mtype,
            tmdb_id=tid,
        )
        resources = parse_resources_from_rsc_chunks(chunks)
        if resources is not None:
            return resources, detail_media

        # 兼容部分场景需要 RSC: 1 才返回 Flight 资源分片（同样支持软跳转跟进）
        try:
            rsc_status, rsc_headers, rsc_body, _rsc_url, rsc_chunks = (
                self._http_get_with_next_redirects(final_url or url, rsc=True)
            )
            if rsc_status == 200 and rsc_body:
                if detail_media is None:
                    detail_media = parse_detail_media_from_rsc_chunks(
                        rsc_chunks,
                        media_type=mtype,
                        tmdb_id=tid,
                    )
                rsc_resources = parse_resources_from_rsc_chunks(rsc_chunks)
                if rsc_resources is not None:
                    return rsc_resources, detail_media
        except Re0ChallengeError as exc:
            self._trip_circuit(str(exc))
            raise
        except Re0AuthError:
            raise
        except Re0Error:
            pass

        # 检查页面本身是否是纯 JSON（兼容自定义代理/接口返回）
        if "json" in headers.get("content-type", "").lower():
            try:
                return parse_resources_from_json(json.loads(body)), detail_media
            except ValueError:
                pass

        return [], detail_media

    def get_resources(
        self,
        media_type: str,
        tmdb_id: str | int,
    ) -> List[Re0ResourceItem]:
        """拉取指定 TMDB 作品在 re0.me 上的全部 115 网盘资源列表（绝不自动解锁）。"""
        resources, _ = self.get_resources_with_media(media_type, tmdb_id)
        return resources

    def unlock_resource(
        self,
        slug: str,
        *,
        on_progress: Optional[Callable[[str, str, str], None]] = None,
    ) -> Re0UnlockOutcome:
        """获取或解锁 re0.me 的 115 资源分享链接。

        先走纯 HTTP 检查是否已解锁或直接跳转 115；若需交互式点击“确认解锁”且已启用
        MoviePilot V3 `app.sdk.browser`，则使用宿主受控浏览器上下文完成确认。

        `on_progress(stage, state, detail)` 可选回调：
        - `stage`: `"fetch_resource"` 或 `"browser_unlock"`
        - `state`: `"start" | "update" | "done" | "skip" | "fail"`
        """
        def _emit(stage: str, state: str, detail: str) -> None:
            if on_progress is not None:
                on_progress(stage, state, detail)

        clean_slug = (slug or "").strip()
        if not _SLUG_PATTERN.fullmatch(clean_slug):
            _emit("fetch_resource", "fail", "无效的 re0.me 资源 slug")
            raise Re0Error("无效的 re0.me 资源 slug")

        self._ensure_ready(require_cookie=True)
        resource_url = f"{self._config.normalized_base_url()}/resource/115/{clean_slug}"
        _emit("fetch_resource", "start", f"请求 re0.me 资源页 /resource/115/{clean_slug}")

        # 步骤 1：不自动跟随跨站跳转，直接捕获可能已存在的 302 -> 115 分享链接
        try:
            status, headers, body, final_url = self._http_get(
                resource_url,
                rsc=False,
                follow_redirects=False,
            )
            location = headers.get("location") or headers.get("Location") or ""
            if status in (301, 302, 303, 307, 308) and location:
                direct = parse_single_share_link(location)
                if direct:
                    _emit("fetch_resource", "done", f"资源已解锁（HTTP 跳转命中 {direct.share_code}）")
                    _emit("browser_unlock", "skip", "资源已直接返回 115 链接，跳过浏览器解锁")
                    return Re0UnlockOutcome(
                        share_url=direct.normalized_url,
                        already_owned=True,
                        receive_code=direct.receive_code,
                    )
                if "/login" in location.lower():
                    _emit("fetch_resource", "fail", "登录态已失效（跳转登录页）")
                    raise Re0AuthError("re0.me 登录态已失效，无法解锁资源，请更新 Cookie")
            detect_challenge_or_auth_error(status, headers, body, final_url)
        except Re0ChallengeError as exc:
            self._trip_circuit(str(exc))
            _emit("fetch_resource", "fail", str(exc))
            raise
        except Re0Error as exc:
            _emit("fetch_resource", "fail", str(exc))
            raise

        # 步骤 2：完整跟随同站页面及 NEXT_REDIRECT（/resource/115/{slug} -> /resource/{slug}），检查是否已露出 115 链接
        try:
            _emit("fetch_resource", "update", "跟进 Next.js 软跳转并检查页面是否已包含 115 链接")
            _status2, _headers2, body2, final_url2, chunks2 = (
                self._http_get_with_next_redirects(resource_url, rsc=False)
            )
            direct_final = parse_single_share_link(final_url2)
            if direct_final:
                _emit("fetch_resource", "done", f"资源已解锁（软跳转命中 {direct_final.share_code}）")
                _emit("browser_unlock", "skip", "资源已直接返回 115 链接，跳过浏览器解锁")
                return Re0UnlockOutcome(
                    share_url=direct_final.normalized_url,
                    already_owned=True,
                    receive_code=direct_final.receive_code,
                )
        except Re0ChallengeError as exc:
            self._trip_circuit(str(exc))
            _emit("fetch_resource", "fail", str(exc))
            raise
        except Re0Error as exc:
            _emit("fetch_resource", "fail", str(exc))
            raise

        extracted = extract_share_link_from_resource_page(chunks2, body2)
        if extracted:
            _emit("fetch_resource", "done", f"资源已解锁（页面直接提取 {extracted.share_code}）")
            _emit("browser_unlock", "skip", "资源已拥有，跳过浏览器上下文解锁")
            return Re0UnlockOutcome(
                share_url=extracted.normalized_url,
                already_owned=True,
                receive_code=extracted.receive_code,
            )

        _emit("fetch_resource", "done", f"页面尚未解锁，准备进入解锁页 {urlsplit(final_url2 or resource_url).path}")

        # 步骤 3：需点击确认解锁按钮时，按配置走 MP V3 官方 app.sdk.browser
        if not self._config.re0_enable_browser_unlock:
            msg = "该资源尚未解锁，纯 HTTP 模式无法提交页面交互解锁；请在设置中开启「启用 MP 浏览器上下文解锁」，或在浏览器解锁后粘贴 115 链接转存"
            _emit("browser_unlock", "fail", msg)
            raise Re0UnlockUnavailableError(msg)

        return self._unlock_via_sdk_browser(final_url2 or resource_url, on_progress=on_progress)

    def _parse_cookie_items_for_browser(self) -> List[Dict[str, Any]]:
        """将 Cookie 字符串拆分为 Playwright `add_cookies` 兼容列表（使用 url 兼容 __Host-* Cookie）。"""
        base_url = f"{self._config.normalized_base_url()}/"
        items: List[Dict[str, Any]] = []
        for pair in (self._config.re0_cookie or "").split(";"):
            part = pair.strip()
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name:
                continue
            items.append(
                {
                    "name": name,
                    "value": value,
                    "url": base_url,
                }
            )
        return items

    def _open_sdk_browser_context(self) -> Any:
        """获取 MoviePilot V3 官方同步浏览器上下文管理器（不传递不支持的 cookies/browser_type）。"""
        from contextlib import contextmanager

        launcher = self._browser_context_launcher
        proxy_url = self._resolve_mp_proxy()

        if launcher is not None:
            return launcher(headless=True)

        try:
            from app.sdk import browser as browser_sdk
        except ImportError as exc:
            raise Re0UnlockUnavailableError(
                "当前运行环境缺少 MoviePilot V3 app.sdk.browser，无法执行页面交互解锁"
            ) from exc

        ctx_manager_fn = getattr(browser_sdk, "browser_context", None)
        launch_fn = getattr(browser_sdk, "launch_browser_context", None)

        if callable(ctx_manager_fn):
            @contextmanager
            def _managed() -> Any:
                kwargs: Dict[str, Any] = {"headless": True}
                if proxy_url:
                    kwargs["proxy"] = proxy_url
                try:
                    cm = ctx_manager_fn(**kwargs)
                except TypeError:
                    cm = ctx_manager_fn(headless=True)
                with cm as ctx:
                    yield ctx

            return _managed()

        if callable(launch_fn):
            @contextmanager
            def _wrapped() -> Any:
                kwargs: Dict[str, Any] = {"headless": True}
                if proxy_url:
                    kwargs["proxy"] = proxy_url
                try:
                    ctx = launch_fn(**kwargs)
                except TypeError:
                    ctx = launch_fn(headless=True)
                try:
                    yield ctx
                finally:
                    close_fn = getattr(ctx, "close", None)
                    if callable(close_fn):
                        close_fn()

            return _wrapped()

        raise Re0UnlockUnavailableError(
            "MoviePilot V3 app.sdk.browser 未暴露 browser_context 或 launch_browser_context"
        )

    def _extract_share_url_from_page(self, page: Any) -> Optional[str]:
        """从浏览器当前页面 URL、DOM 元素或 RSC/源码中提取 115 分享链接（含访问码）。"""
        current_url = str(getattr(page, "url", "") or "")
        direct = parse_single_share_link(current_url)
        if direct and direct.receive_code:
            return direct.normalized_url

        js_candidate: Optional[ParsedShareLink] = None
        if hasattr(page, "evaluate"):
            try:
                js_res = page.evaluate(_EXTRACT_SHARE_URL_JS)
                if isinstance(js_res, dict) and isinstance(js_res.get("url"), str):
                    js_candidate = parse_single_share_link(
                        js_res["url"],
                        receive_code=str(js_res.get("code") or ""),
                    )
                elif isinstance(js_res, str) and js_res.strip():
                    js_candidate = parse_single_share_link(js_res)
                if js_candidate and js_candidate.receive_code:
                    return js_candidate.normalized_url
            except Exception as exc:
                if _is_navigation_destroyed_error(exc):
                    raise

        html_body = page.content() or ""
        chunks = extract_next_f_chunks_from_html(html_body)
        page_candidate = extract_share_link_from_resource_page(chunks, html_body)

        candidates = [c for c in (direct, js_candidate, page_candidate) if c is not None]
        best = _merge_parsed_candidates(candidates)
        return best.normalized_url if best else None

    def _unlock_via_sdk_browser(
        self,
        resource_url: str,
        *,
        on_progress: Optional[Callable[[str, str, str], None]] = None,
    ) -> Re0UnlockOutcome:
        """通过 MoviePilot V3 官方 `app.sdk.browser.browser_context` 注入 Cookie 并点击确认解锁。

        严格不执行任何验证码或 Cloudflare 绕过；一旦检测到人机校验或登录跳转立即中止。
        """
        def _emit(state: str, detail: str) -> None:
            if on_progress is not None:
                on_progress("browser_unlock", state, detail)

        cookies = self._parse_cookie_items_for_browser()
        _emit("start", "正在启动 MoviePilot V3 浏览器上下文...")
        try:
            with self._open_sdk_browser_context() as ctx:
                if cookies and hasattr(ctx, "add_cookies"):
                    _emit("update", f"正在注入 {len(cookies)} 项 re0.me Cookie...")
                    ctx.add_cookies(cookies)

                page = ctx.pages[0] if getattr(ctx, "pages", None) else ctx.new_page()
                _emit("update", f"正在打开资源页 {urlsplit(resource_url).path} ...")
                page.goto(resource_url, wait_until="domcontentloaded", timeout=25000)
                _emit("update", "页面已加载，等待 React 水合与解锁按钮就绪...")

                confirm_btn = page.get_by_role(
                    "button",
                    name=re.compile(r"^(确认解锁|确定解锁|免费解锁|立即解锁|Confirm unlock)$"),
                ).first

                submitted = False
                deadline = time.monotonic() + 25.0
                while time.monotonic() < deadline:
                    current_url = str(getattr(page, "url", resource_url) or "")
                    if urlsplit(current_url).path.rstrip("/") == "/login":
                        raise Re0AuthError("re0.me 登录态已失效，请更新 Cookie")

                    try:
                        found_url = self._extract_share_url_from_page(page)
                    except Exception as exc:
                        if _is_navigation_destroyed_error(exc):
                            page.wait_for_timeout(250)
                            continue
                        raise

                    if found_url:
                        parsed = parse_single_share_link(found_url)
                        code_label = parsed.share_code if parsed else "115分享"
                        _emit(
                            "done",
                            f"已提取 115 分享链接（{code_label}{'，原已解锁' if not submitted else '，本次解锁成功'}）",
                        )
                        return Re0UnlockOutcome(
                            share_url=parsed.normalized_url if parsed else found_url,
                            already_owned=not submitted,
                            receive_code=parsed.receive_code if parsed else "",
                        )

                    try:
                        content_lower = (page.content() or "")[:12000].lower()
                    except Exception as exc:
                        if _is_navigation_destroyed_error(exc):
                            page.wait_for_timeout(250)
                            continue
                        raise

                    if any(sig in content_lower for sig in _CF_SIGNALS[:4]):
                        err = Re0ChallengeError(
                            "re0.me 在解锁页触发 Cloudflare/人机校验，已中止操作（不尝试绕过）"
                        )
                        self._trip_circuit(str(err))
                        raise err

                    # 检测站点自身返回的错误 Toast（如积分不足、权限受限）
                    if hasattr(page, "locator"):
                        try:
                            danger = page.locator('[data-slot="toast"].toast--danger').first
                            if danger.is_visible():
                                toast_text = (danger.inner_text() or "").strip()
                                if toast_text:
                                    raise Re0Error(f"re0.me 解锁失败：{toast_text}")
                        except Re0Error:
                            raise
                        except Exception:
                            pass

                    if not submitted:
                        try:
                            btn_visible = confirm_btn.is_visible()
                            btn_enabled = (
                                confirm_btn.is_enabled()
                                if hasattr(confirm_btn, "is_enabled")
                                else True
                            )
                        except Exception:
                            btn_visible = False
                            btn_enabled = False

                        if btn_visible and btn_enabled:
                            _emit("update", "已找到解锁按钮，正在点击「确认解锁」...")
                            confirm_btn.click(timeout=10000)
                            submitted = True
                            _emit("update", "已点击「确认解锁」，正在等待 115 分享链接返回...")
                            deadline = time.monotonic() + 25.0

                    page.wait_for_timeout(250)

                detail = (
                    "点击确认解锁后超时未能提取到 115 分享链接"
                    if submitted
                    else "页面未出现「确认解锁」按钮且未发现 115 分享链接，可能登录态不足或需在网页端解锁"
                )
                raise Re0UnlockUnavailableError(detail)
        except Re0Error as exc:
            _emit("fail", str(exc))
            raise
        except Exception as exc:
            detail = _redact_secret_text(str(exc), self._config.re0_cookie)
            suffix = f"：{detail}" if detail else ""
            msg = f"浏览器上下文解锁失败：{type(exc).__name__}{suffix}"
            _emit("fail", msg)
            raise Re0Error(msg) from exc

    def probe_session(self) -> Dict[str, Any]:
        """只读探测 re0.me 连通性与 Cookie 配置状态（不触发任何解锁）。"""
        if not (self._config.re0_cookie or "").strip():
            return {
                "ok": False,
                "configured": False,
                "circuit_open": self.circuit_open,
                "message": "尚未配置 re0.me Cookie（已预留配置位，验收时填入即可）",
            }
        if self.circuit_open:
            return {
                "ok": False,
                "configured": True,
                "circuit_open": True,
                "message": self.circuit_reason,
            }
        try:
            url = f"{self._config.normalized_base_url()}/search?query=test&type=multi"
            status, headers, body, final_url = self._http_get(url, rsc=False)
            detect_challenge_or_auth_error(status, headers, body, final_url)
            return {
                "ok": status == 200,
                "configured": True,
                "circuit_open": False,
                "status_code": status,
                "message": "re0.me 会话连通正常" if status == 200 else f"返回状态码 {status}",
            }
        except Re0ChallengeError as exc:
            self._trip_circuit(str(exc))
            return {
                "ok": False,
                "configured": True,
                "circuit_open": True,
                "message": str(exc),
            }
        except Re0Error as exc:
            return {
                "ok": False,
                "configured": True,
                "circuit_open": False,
                "message": str(exc),
            }
