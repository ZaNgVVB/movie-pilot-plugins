"""Re0 115 转存助手的 Pydantic 请求与响应数据契约（MoviePilot V3）。"""

from __future__ import annotations

from typing import Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field


class PresetDirItem(BaseModel):
    """预设 115 目标目录项。"""

    label: str
    key: str
    path: str


class CredentialStatus(BaseModel):
    """115 凭据与 re0.me 会话的只读脱敏状态。"""

    p115_ready: bool = False
    p115_source: Literal[
        "p115disk_runtime",
        "p115disk_config",
        "p115strmhelper_config",
        "manual_cookie",
        "none",
    ] = "none"
    p115_source_label: str = "未配置"
    p115_disk_name: str = "115网盘Plus"
    re0_cookie_configured: bool = False
    re0_base_url: str = "https://re0.me"
    re0_circuit_open: bool = False
    re0_circuit_reason: str = ""


class PluginStatusData(BaseModel):
    """插件整体运行状态与预设目录信息。"""

    enabled: bool = False
    plugin_id: str = "Re0Transfer115"
    plugin_version: str = "1.0.0"
    auto_subscribe_enabled: bool = False
    auto_max_points: int = 0
    auto_organize: bool = False
    sidebar_nav_enabled: bool = True
    credentials: CredentialStatus = Field(default_factory=CredentialStatus)
    default_target_dir: str = "/我的接收/Re0转存"
    preset_dirs: List[PresetDirItem] = Field(default_factory=list)
    history_count: int = 0
    dedup_count: int = 0


class Re0MediaItem(BaseModel):
    """re0.me 搜索命中的影视条目。"""

    tmdb_id: str
    media_type: Literal["movie", "tv"] = "movie"
    media_source: str = "themoviedb"
    title: str
    original_title: str = ""
    year: str = ""
    poster: str = ""
    overview: str = ""
    source_hint: str = "re0"


class Re0ResourceItem(BaseModel):
    """re0.me 条目下的单条 115 网盘资源。"""

    slug: str
    href: str
    title: str
    user: str = ""
    posted_at: str = ""
    size: str = ""
    resolution: str = ""
    video_resolution: List[str] = Field(default_factory=list)
    source: List[str] = Field(default_factory=list)
    subtitle_language: List[str] = Field(default_factory=list)
    subtitle_type: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    is_free: bool = True
    is_unlocked: bool = False
    unlock_points: int = 0
    validate_status: str = ""
    already_transferred: bool = False


class Re0SearchResponse(BaseModel):
    """re0.me 搜索结果响应。"""

    query: str
    search_type: str = "multi"
    items: List[Re0MediaItem] = Field(default_factory=list)
    used_mp_fallback: bool = False
    prefer_image_proxy: bool = False
    warning: str = ""


class Re0ResourceListResponse(BaseModel):
    """re0.me 某部影视的 115 资源列表。"""

    media_type: Literal["movie", "tv"]
    tmdb_id: str
    resources: List[Re0ResourceItem] = Field(default_factory=list)
    media: Optional[Re0MediaItem] = None
    prefer_image_proxy: bool = False
    warning: str = ""


class Re0UnlockRequest(BaseModel):
    """仅解锁 re0.me 115 资源并返回分享链接（供预览目录树与选集使用）。"""

    slug: str = Field(min_length=1)
    title: str = ""
    media_type: Literal["movie", "tv", "anime", "default"] = "default"
    tmdb_id: str = ""
    unlock_points: int = Field(default=0, ge=0)
    confirm_paid: bool = False
    force_refresh: bool = False


class Re0UnlockResponse(BaseModel):
    """re0.me 仅解锁（预览选集前）返回结果。"""

    status: Literal["unlocked", "confirmation_required", "failed"]
    slug: str
    title: str = ""
    unlock_points: int = 0
    requires_confirmation: bool = False
    already_owned: bool = False
    share_code: str = ""
    share_url: str = ""
    receive_code: str = ""
    detail: str = ""


class Re0TransferRequest(BaseModel):
    """从 re0.me 解锁并转存单条 115 资源的请求体。"""

    slug: str = Field(min_length=1)
    title: str = ""
    media_type: Literal["movie", "tv", "anime", "default"] = "default"
    tmdb_id: str = ""
    unlock_points: int = Field(default=0, ge=0)
    confirm_paid: bool = False
    target_dir: Optional[str] = None
    category: Optional[str] = None
    auto_organize: Optional[bool] = None
    direct_share_url: Optional[str] = None
    receive_code: str = ""
    file_ids: List[str] = Field(default_factory=list)
    file_names: List[str] = Field(default_factory=list)
    already_owned: Optional[bool] = None


class Re0TransferResult(BaseModel):
    """re0.me 资源解锁与转存结果。"""

    status: Literal[
        "transferred",
        "confirmation_required",
        "already_transferred",
        "failed",
    ]
    slug: str
    title: str = ""
    unlock_points: int = 0
    requires_confirmation: bool = False
    already_owned: bool = False
    share_code: str = ""
    target_dir: str = ""
    target_cid: Optional[int] = None
    organized: bool = False
    detail: str = ""


class ShareLinkParseRequest(BaseModel):
    """批量文本提取 115 分享链接请求体。"""

    text: str = Field(default="")


class ParsedShareLink(BaseModel):
    """解析并规范化后的单条 115 分享链接。"""

    raw_url: str
    normalized_url: str
    share_code: str
    receive_code: str = ""
    domain: str = "115cdn.com"


class ShareLinkParseResponse(BaseModel):
    """批量文本提取 115 链接响应体。"""

    items: List[ParsedShareLink] = Field(default_factory=list)
    invalid_lines: List[str] = Field(default_factory=list)


class SharePreviewRequest(BaseModel):
    """预览 115 分享内容目录树的请求体。"""

    url: str = Field(min_length=1)
    receive_code: str = ""
    cid: Union[str, int] = "0"
    limit: int = Field(default=200, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class ShareFileNode(BaseModel):
    """115 分享快照中的单个文件或文件夹节点。"""

    file_id: str
    name: str
    is_dir: bool = False
    size: int = 0
    cid: str = ""
    sha1: str = ""


class SharePreviewResponse(BaseModel):
    """115 分享目录树预览结果。"""

    share_code: str
    receive_code: str = ""
    share_title: str = ""
    total_size: int = 0
    total_count: int = 0
    current_cid: str = "0"
    offset: int = 0
    has_more: bool = False
    items: List[ShareFileNode] = Field(default_factory=list)


class ShareTransferRequest(BaseModel):
    """手动输入 115 链接（单条或批量混排文案）转存请求体。"""

    text: str = Field(default="")
    url: Optional[str] = None
    receive_code: str = ""
    file_ids: List[str] = Field(default_factory=list)
    file_names: List[str] = Field(default_factory=list)
    target_dir: Optional[str] = None
    category: Optional[str] = None
    auto_organize: Optional[bool] = None


class SingleShareTransferResult(BaseModel):
    """单条 115 分享链接的转存回执。"""

    success: bool
    share_code: str = ""
    normalized_url: str = ""
    target_dir: str = ""
    target_cid: Optional[int] = None
    selected_count: int = 0
    transferred_names: List[str] = Field(default_factory=list)
    error_code: str = ""
    message: str = ""
    organized: bool = False


class BatchShareTransferResponse(BaseModel):
    """批量 115 分享链接转存汇总结果。"""

    total: int = 0
    succeeded: int = 0
    failed: int = 0
    results: List[SingleShareTransferResult] = Field(default_factory=list)


class TaskStepItem(BaseModel):
    """转存任务时间轴中的单个执行步骤。"""

    key: str
    title: str
    status: Literal["pending", "running", "success", "skipped", "failed"] = "pending"
    started_at: str = ""
    finished_at: str = ""
    duration_ms: Optional[int] = None
    detail: str = ""


class TransferTaskState(BaseModel):
    """异步转存任务的实时状态与完整时间轴。"""

    task_id: str
    task_type: Literal["re0_transfer", "share_transfer"]
    title: str
    status: Literal["queued", "running", "success", "failed", "confirmation_required"] = "queued"
    queue_position: int = 0
    created_at: str = ""
    started_at: str = ""
    finished_at: str = ""
    total_duration_ms: Optional[int] = None
    target_dir: str = ""
    share_code: str = ""
    slug: str = ""
    unlock_points: int = 0
    requires_confirmation: bool = False
    organized: bool = False
    can_retry: bool = False
    message: str = ""
    steps: List[TaskStepItem] = Field(default_factory=list)
    share_results: List["SingleShareTransferResult"] = Field(default_factory=list)


class TaskListResponse(BaseModel):
    """内存中的任务列表与当前活跃计数。"""

    running_count: int = 0
    queued_count: int = 0
    items: List[TransferTaskState] = Field(default_factory=list)


class TransferHistoryRecord(BaseModel):
    """转存历史与订阅命中审计记录（不含任何 Cookie / 提取码明文）。"""

    id: str
    created_at: str
    source: Literal["re0_manual", "re0_subscribe", "share_link"]
    title: str
    media_type: str = ""
    media_identity: str = ""
    slug: str = ""
    share_code: str = ""
    unlock_points: int = 0
    target_dir: str = ""
    status: Literal["success", "failed", "skipped"] = "success"
    message: str = ""
    organized: bool = False
    task_id: str = ""
    total_duration_ms: Optional[int] = None
    steps: List[TaskStepItem] = Field(default_factory=list)


class HistoryListResponse(BaseModel):
    """历史记录分页列表。"""

    total: int = 0
    items: List[TransferHistoryRecord] = Field(default_factory=list)


class SubscribeSyncItemResult(BaseModel):
    """单条 MP 订阅自动搜转的执行结果。"""

    subscribe_id: Optional[int] = None
    name: str
    media_identity: str = ""
    season: Optional[int] = None
    status: Literal["transferred", "skipped", "no_match", "failed"]
    slug: str = ""
    share_code: str = ""
    unlock_points: int = 0
    target_dir: str = ""
    detail: str = ""


class SubscribeSyncRunResponse(BaseModel):
    """一次 MP 订阅巡检的汇总结果。"""

    checked: int = 0
    transferred: int = 0
    skipped: int = 0
    failed: int = 0
    circuit_broken: bool = False
    message: str = ""
    items: List[SubscribeSyncItemResult] = Field(default_factory=list)


class ClearHistoryRequest(BaseModel):
    """清空历史或去重记录请求体。"""

    clear_history: bool = True
    clear_dedup: bool = False


class ClearHistoryResponse(BaseModel):
    """清空历史或去重记录结果。"""

    cleared_history: bool = False
    cleared_dedup: bool = False


class ConfigProbeResponse(BaseModel):
    """凭据连通性测试结果。"""

    p115: Dict[str, object] = Field(default_factory=dict)
    re0: Dict[str, object] = Field(default_factory=dict)
