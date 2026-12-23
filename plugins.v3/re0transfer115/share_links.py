"""115 网盘分享链接与提取码解析工具。

支持从单条或混排多行中文文案中提取 115.com / 115cdn.com / anxia.com 分享链接与提取码，
并在保持出现顺序的前提下自动去重。
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from .schemas import ParsedShareLink


SUPPORTED_115_HOSTS = ("115.com", "115cdn.com", "anxia.com")
_TRAILING_JUNK = frozenset(".,;，。；、）)」』\"'<>[]【】")

_URL_PATTERN = re.compile(r"https?://[^\s<>\"'）)」』【】]+", re.IGNORECASE)
_SHARE_PATH_PATTERN = re.compile(r"^/s/([A-Za-z0-9_-]+)/?$")
_RECEIVE_CODE_INLINE_PATTERN = re.compile(
    r"(?:提取码|访问码|分享码|密码|pwd|password|code)\s*[:：=]?\s*([A-Za-z0-9]{4})\b",
    re.IGNORECASE,
)
_FRAGMENT_CODE_PATTERN = re.compile(r"^[A-Za-z0-9]{4}$")
_PURE_CODE_LINE_PATTERN = re.compile(
    r"^\s*(?:提取码|访问码|分享码|密码)\s*[:：=]?\s*([A-Za-z0-9]{4})\s*$",
    re.IGNORECASE,
)


def normalize_url_token(raw: str) -> str:
    """清理 URL 末尾误粘连的标点与全角括号。"""
    cleaned = (raw or "").strip()
    while cleaned and cleaned[-1] in _TRAILING_JUNK:
        cleaned = cleaned[:-1].rstrip()
    return cleaned


def is_supported_115_host(hostname: Optional[str]) -> bool:
    """判断域名是否属于 115 官方分享域名或其子域名。"""
    if not hostname:
        return False
    host = hostname.lower().strip(".")
    return any(host == base or host.endswith(f".{base}") for base in SUPPORTED_115_HOSTS)


def parse_single_share_link(
    url: str,
    receive_code: str = "",
) -> Optional[ParsedShareLink]:
    """解析单条 115 分享链接，返回标准化后的分享码与提取码。"""
    cleaned = normalize_url_token(url)
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None

    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.username or parsed.password:
        return None
    if not is_supported_115_host(parsed.hostname):
        return None

    path_match = _SHARE_PATH_PATTERN.match(parsed.path or "")
    if not path_match:
        return None
    share_code = path_match.group(1)

    query_params = parse_qs(parsed.query)
    code = (receive_code or "").strip()
    if not code:
        for key in ("password", "pwd", "receive_code", "code"):
            values = query_params.get(key)
            if values and values[0].strip():
                code = values[0].strip()
                break
    if not code and parsed.fragment:
        frag = parsed.fragment.strip()
        if _FRAGMENT_CODE_PATTERN.match(frag):
            code = frag
        else:
            frag_match = _RECEIVE_CODE_INLINE_PATTERN.search(frag)
            if frag_match:
                code = frag_match.group(1)

    domain = (parsed.hostname or "115cdn.com").lower()
    normalized = f"https://115cdn.com/s/{share_code}"
    if code:
        normalized = f"{normalized}?password={code}"

    return ParsedShareLink(
        raw_url=cleaned,
        normalized_url=normalized,
        share_code=share_code,
        receive_code=code,
        domain=domain,
    )


def _extract_nearby_code(line: str, url_end: int, next_line: str = "") -> str:
    """从链接所在行后半段或紧邻下一行提取 4 位提取码。"""
    tail = line[url_end : url_end + 80]
    match = _RECEIVE_CODE_INLINE_PATTERN.search(tail)
    if match:
        return match.group(1)

    # 同一行链接前缀中可能先写提取码再写链接
    prefix_match = _RECEIVE_CODE_INLINE_PATTERN.search(line[: max(0, url_end)])
    if prefix_match:
        return prefix_match.group(1)

    # 常见“第 1 行链接 + 第 2 行提取码”文案格式
    if next_line and not _URL_PATTERN.search(next_line):
        next_match = _PURE_CODE_LINE_PATTERN.match(next_line)
        if next_match:
            return next_match.group(1)
        inline_next = _RECEIVE_CODE_INLINE_PATTERN.search(next_line)
        if inline_next:
            return inline_next.group(1)
    return ""


def extract_115_share_links(text: str) -> Tuple[List[ParsedShareLink], List[str]]:
    """从单行或多行混排文案中提取所有 115 分享链接与提取码。

    返回 `(已规范化且去重保序的链接列表, 含 URL 但无法识别为 115 分享的行列表)`。
    """
    if not text or not isinstance(text, str):
        return [], []

    lines = text.splitlines()
    ordered_codes: List[str] = []
    by_code: Dict[str, ParsedShareLink] = {}
    invalid_lines: List[str] = []

    for idx, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            continue
        next_line = lines[idx + 1].strip() if idx + 1 < len(lines) else ""
        url_matches = list(_URL_PATTERN.finditer(line))
        if not url_matches:
            continue

        matched_any_115 = False
        for m in url_matches:
            candidate = normalize_url_token(m.group(0))
            parsed = parse_single_share_link(candidate)
            if not parsed:
                continue
            matched_any_115 = True
            if not parsed.receive_code:
                nearby_code = _extract_nearby_code(line, m.end(), next_line)
                if nearby_code:
                    parsed = parse_single_share_link(candidate, receive_code=nearby_code) or parsed

            existing = by_code.get(parsed.share_code)
            if existing is None:
                ordered_codes.append(parsed.share_code)
                by_code[parsed.share_code] = parsed
            elif not existing.receive_code and parsed.receive_code:
                by_code[parsed.share_code] = parsed

        if not matched_any_115:
            invalid_lines.append(line)

    return [by_code[code] for code in ordered_codes], invalid_lines
