"""Re0 115 转存助手配置模型与目录归类规则。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


DEFAULT_RE0_BASE_URL = "https://re0.me"
DEFAULT_CRON = "0 */2 * * *"
DEFAULT_QUALITY_PRIORITY = ["2160p", "4k", "remux", "原盘", "杜比视界", "hdr", "1080p"]


class Re0TransferConfig(BaseModel):
    """插件持久化配置结构。"""

    enabled: bool = False
    notify: bool = True
    sidebar_nav_enabled: bool = True

    # re0.me 网页 Cookie 会话配置（预留，用户验收时填写）
    re0_base_url: str = DEFAULT_RE0_BASE_URL
    re0_cookie: str = ""
    re0_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/134.0.0.0 Safari/537.36"
    )
    re0_enable_browser_unlock: bool = True
    re0_request_timeout: int = Field(default=25, ge=5, le=120)

    # 115 凭据复用策略：优先 P115Disk -> P115StrmHelper -> 手动覆盖兜底
    reuse_p115disk: bool = True
    reuse_p115strmhelper: bool = True
    p115disk_plugin_id: str = "P115Disk"
    p115strmhelper_plugin_id: str = "P115StrmHelper"
    u115_cookie: str = ""
    p115_request_interval: float = Field(default=2.5, ge=0.5, le=30.0)

    # 转存目标目录配置
    default_target_dir: str = "/我的接收/Re0转存"
    movie_target_dir: str = "/我的接收/Re0转存/电影"
    tv_target_dir: str = "/我的接收/Re0转存/剧集"
    anime_target_dir: str = "/我的接收/Re0转存/动漫"
    custom_target_dirs: List[str] = Field(default_factory=list)
    auto_organize: bool = False

    # 积分安全守卫与自动订阅搜转配置
    auto_subscribe_enabled: bool = False
    auto_subscribe_cron: str = DEFAULT_CRON
    auto_subscribe_on_added: bool = False
    auto_max_points: int = Field(default=0, ge=0, le=10000)
    auto_batch_limit: int = Field(default=10, ge=1, le=100)
    include_keywords: str = ""
    exclude_keywords: str = "TC,TS,枪版,预告,花絮"
    quality_priority: str = "2160p,4K,Remux,原盘,杜比视界,HDR,1080p"
    onlyonce: bool = False

    def normalized_base_url(self) -> str:
        """返回去除末尾斜杠的 re0 基础域名。"""
        base = (self.re0_base_url or DEFAULT_RE0_BASE_URL).strip().rstrip("/")
        return base or DEFAULT_RE0_BASE_URL

    def normalized_dir(self, path: Optional[str]) -> str:
        """规范化 115 网盘 POSIX 绝对路径。"""
        raw = (path or self.default_target_dir or "/我的接收/Re0转存").strip()
        raw = raw.replace("\\", "/")
        if not raw.startswith("/"):
            raw = f"/{raw}"
        parts = [part for part in raw.split("/") if part]
        return "/" + "/".join(parts) if parts else "/"

    def resolve_target_dir(
        self,
        *,
        category: Optional[str] = None,
        override_dir: Optional[str] = None,
    ) -> str:
        """根据临时覆盖目录或媒体分类选择最终 115 接收目录。"""
        if override_dir and override_dir.strip():
            return self.normalized_dir(override_dir)
        cat = (category or "").strip().lower()
        if cat in ("movie", "电影"):
            return self.normalized_dir(self.movie_target_dir or self.default_target_dir)
        if cat in ("tv", "剧集", "电视剧", "series"):
            return self.normalized_dir(self.tv_target_dir or self.default_target_dir)
        if cat in ("anime", "动漫", "动画"):
            return self.normalized_dir(self.anime_target_dir or self.default_target_dir)
        return self.normalized_dir(self.default_target_dir)

    def preset_dirs(self) -> List[Dict[str, str]]:
        """返回供前端快捷切换的预设目录列表（按路径去重保序）。"""
        candidates = [
            ("默认目录", "default", self.default_target_dir),
            ("电影目录", "movie", self.movie_target_dir),
            ("剧集目录", "tv", self.tv_target_dir),
            ("动漫目录", "anime", self.anime_target_dir),
        ]
        for idx, custom in enumerate(self.custom_target_dirs or [], start=1):
            if custom and custom.strip():
                candidates.append((f"自定义目录 {idx}", f"custom_{idx}", custom))

        result: List[Dict[str, str]] = []
        seen: set[str] = set()
        for label, key, raw_path in candidates:
            path = self.normalized_dir(raw_path)
            if path in seen:
                continue
            seen.add(path)
            result.append({"label": label, "key": key, "path": path})
        return result

    def quality_priority_tokens(self) -> List[str]:
        """解析画质与版本优先级关键词列表。"""
        raw = self.quality_priority or ""
        tokens = [
            token.strip().lower()
            for token in raw.replace("，", ",").split(",")
            if token.strip()
        ]
        return tokens or list(DEFAULT_QUALITY_PRIORITY)

    def include_keyword_tokens(self) -> List[str]:
        """解析必须包含的关键词列表。"""
        raw = self.include_keywords or ""
        return [
            token.strip().lower()
            for token in raw.replace("，", ",").split(",")
            if token.strip()
        ]

    def exclude_keyword_tokens(self) -> List[str]:
        """解析排除关键词列表。"""
        raw = self.exclude_keywords or ""
        return [
            token.strip().lower()
            for token in raw.replace("，", ",").split(",")
            if token.strip()
        ]

    def to_default_dict(self) -> Dict[str, Any]:
        """导出供 MP V3 get_form() 使用的默认字典。"""
        return self.model_dump()

    @classmethod
    def from_raw(cls, raw: Optional[Dict[str, Any]]) -> "Re0TransferConfig":
        """容错加载宿主配置字典，忽略未知字段并补齐默认值。"""
        if not isinstance(raw, dict):
            return cls()
        known = set(cls.model_fields.keys())
        filtered: Dict[str, Any] = {}
        for key, value in raw.items():
            if key not in known or value is None:
                continue
            if key == "custom_target_dirs" and isinstance(value, str):
                filtered[key] = [
                    line.strip()
                    for line in value.replace("，", "\n").splitlines()
                    if line.strip()
                ]
            else:
                filtered[key] = value
        return cls.model_validate(filtered)


def mask_secret(value: Optional[str]) -> str:
    """脱敏显示 Cookie 等敏感字符串，避免写入日志或前端状态。"""
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "***"
    return f"{text[:4]}***{text[-4:]}"
