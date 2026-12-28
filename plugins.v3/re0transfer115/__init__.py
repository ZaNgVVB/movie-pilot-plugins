"""Re0 115 转存助手（MoviePilot V3 插件主类）。

功能概览：
1. 通过 re0.me 网页 Cookie 会话检索影视并查看 115 资源列表，提供付费积分解锁二次确认后转存至 115 网盘。
2. 优先复用已安装的 `P115Disk`（115网盘储存）运行时客户端/Cookie，其次兼容读取 `P115StrmHelper` Cookie，
   并保留手动 115 Cookie 兜底配置。
3. 支持输入单条或多行混排 115 分享链接+提取码，支持整包直转与预览文件树勾选子文件转存。
4. 支持联动 MoviePilot 订阅定时/事件自动搜转（默认零积分消耗、幂等去重、不强行关闭 MP 订阅）。
5. 提供 Vue 3 模块联邦前端页面与可选左侧导航栏全页入口。
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.triggers.cron import CronTrigger

from app import schemas as mp_schemas
from app.schemas.types import EventType, MessageType
from app.sdk import scheduler as scheduler_sdk
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .config import DEFAULT_CRON, Re0TransferConfig
from .p115_service import P115ServiceError, P115TransferService
from .re0_client import (
    Re0AuthError,
    Re0ChallengeError,
    Re0Error,
    Re0UnlockOutcome,
    Re0WebClient,
    normalize_poster_url,
    resolve_mp_image_settings,
)
from .schemas import (
    BatchShareTransferResponse,
    ClearHistoryRequest,
    ClearHistoryResponse,
    ConfigProbeResponse,
    HistoryListResponse,
    PluginStatusData,
    PresetDirItem,
    Re0MediaItem,
    Re0ResourceListResponse,
    Re0SearchResponse,
    Re0TransferRequest,
    Re0TransferResult,
    Re0UnlockRequest,
    Re0UnlockResponse,
    ShareLinkParseRequest,
    ShareLinkParseResponse,
    SharePreviewRequest,
    SharePreviewResponse,
    ShareTransferRequest,
    SingleShareTransferResult,
    SubscribeSyncRunResponse,
    TaskListResponse,
    TaskStepItem,
    TransferHistoryRecord,
    TransferTaskState,
)
from .share_links import extract_115_share_links, parse_single_share_link
from .subscribe_sync import SubscribeAutoTransferEngine
from .task_manager import TaskTimelineTracker, TransferTaskManager


_HISTORY_KEY = "transfer_history"
_DEDUP_KEY = "dedup_records"
_MAX_HISTORY_RECORDS = 300
_MAX_DEDUP_RECORDS = 1000


class Re0Transfer115(_PluginBase):
    """Re0 115 转存助手：re0.me 搜索转存、115 链接转存与 MP 订阅自动搜转。"""

    # 插件元数据（plugin_version 须与 package.v3.json 及 history 首项严格一致）
    plugin_name = "Re0 115 转存助手"
    plugin_desc = (
        "从 re0.me 搜索 115 资源并转存至 115 网盘，优先复用 P115Disk/P115StrmHelper 凭据，"
        "支持 115 链接批量/选文件转存与 MP 订阅自动搜转。"
    )
    plugin_icon = (
        "https://raw.githubusercontent.com/jxxghp/MoviePilot-Frontend/"
        "refs/heads/v2/src/assets/images/misc/u115.png"
    )
    plugin_version = "1.3.3"
    plugin_author = "ZaNgVVB"
    author_url = "https://github.com/ZaNgVVB"
    plugin_config_prefix = "re0transfer115_"
    plugin_order = 50
    auth_level = 1

    def __init__(self) -> None:
        super().__init__()
        self._cfg: Re0TransferConfig = Re0TransferConfig()
        self._data_lock = threading.Lock()
        self._re0_client: Optional[Re0WebClient] = None
        self._p115_service: Optional[P115TransferService] = None
        self._sub_engine: Optional[SubscribeAutoTransferEngine] = None
        self._task_manager: Optional[TransferTaskManager] = None
        self._unlocked_share_cache: Dict[str, Re0UnlockOutcome] = {}

    def init_plugin(self, config: Optional[Dict[str, Any]] = None) -> None:
        """初始化或热重载插件配置与实例级服务（支持重复调用）。"""
        self.stop_service()
        raw_config = config if isinstance(config, dict) else (self.get_config() or {})
        self._cfg = Re0TransferConfig.from_raw(raw_config)

        self._re0_client = Re0WebClient(self._cfg)
        self._p115_service = P115TransferService(
            self._cfg,
            plugin_config_getter=self._safe_get_other_plugin_config,
        )
        self._sub_engine = SubscribeAutoTransferEngine(
            self._cfg,
            self._re0_client,
            self._p115_service,
            is_deduped=self._is_deduped,
            record_transfer=self._record_transfer,
            notifier=self._send_notify,
        )
        self._task_manager = TransferTaskManager()

        # 一次性“立即执行订阅巡检”开关：交给宿主一次性调度器，避免阻塞 init_plugin
        if self._cfg.enabled and self._cfg.onlyonce:
            self._schedule_once_job(
                job_id="subscribe_sync_once",
                func=self.run_subscribe_sync_job,
                name=f"{self.plugin_name} 立即执行订阅巡检",
                delay_seconds=3,
            )
            updated = dict(raw_config)
            updated["onlyonce"] = False
            self._cfg.onlyonce = False
            self.update_config(updated)

    def get_state(self) -> bool:
        """返回当前插件是否处于启用状态。"""
        return bool(self._cfg.enabled)

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        """声明使用 Vue 3 模块联邦远程组件渲染。"""
        return "vue", "dist/assets"

    def get_sidebar_nav(self) -> List[Dict[str, Any]]:
        """按配置将交互页面注册到 MoviePilot 主界面左侧导航栏。"""
        if not self.get_state() or not self._cfg.sidebar_nav_enabled:
            return []
        return [
            {
                "nav_key": "main",
                "title": "Re0 115 转存",
                "icon": "mdi-cloud-download",
                "section": "discovery",
                "permission": "search",
                "order": 30,
            }
        ]

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """本插件以 Web 交互页与订阅联动为主，不注册聊天远程命令。"""
        return []

    def get_form(self) -> Tuple[Optional[List[Dict[str, Any]]], Dict[str, Any]]:
        """Vue 渲染模式下返回 `(None, 默认配置字典)`。"""
        return None, Re0TransferConfig().to_default_dict()

    def get_page(self) -> Optional[List[Dict[str, Any]]]:
        """Vue 渲染模式下由远程 `./Page` 组件承载详情页。"""
        return None

    def get_service(self) -> List[Dict[str, Any]]:
        """启用且打开订阅自动搜转时，注册实例隔离的周期巡检任务。"""
        if not self.get_state() or not self._cfg.auto_subscribe_enabled:
            return []
        cron_expr = (self._cfg.auto_subscribe_cron or DEFAULT_CRON).strip()
        try:
            trigger = CronTrigger.from_crontab(cron_expr)
        except Exception:
            logger.warning(f"【{self.plugin_name}】无效 Cron 表达式 {cron_expr!r}，已回退默认周期 {DEFAULT_CRON}")
            trigger = CronTrigger.from_crontab(DEFAULT_CRON)
        return [
            {
                "id": f"{self.__class__.__name__}.SubscribeSync",
                "name": f"{self.plugin_name} 订阅自动搜转",
                "trigger": trigger,
                "func": self.run_subscribe_sync_job,
                "kwargs": {},
            }
        ]

    def get_api(self) -> List[Dict[str, Any]]:
        """声明 MoviePilot V3 后端 API（全部携带显式 response_model）。"""
        return [
            {
                "path": "/status",
                "endpoint": self.api_get_status,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "查询插件运行状态与 115 凭据复用情况",
                "response_model": mp_schemas.Response[PluginStatusData],
            },
            {
                "path": "/probe",
                "endpoint": self.api_probe_connections,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "检测 115 与 re0.me 会话连通性",
                "response_model": mp_schemas.Response[ConfigProbeResponse],
            },
            {
                "path": "/re0/reset_circuit",
                "endpoint": self.api_reset_re0_circuit,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "重置 re0.me 风控熔断状态",
                "response_model": mp_schemas.Response[PluginStatusData],
            },
            {
                "path": "/re0/search",
                "endpoint": self.api_re0_search,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "搜索 re0.me 影视条目（支持关键词或 TMDB ID）",
                "response_model": mp_schemas.Response[Re0SearchResponse],
            },
            {
                "path": "/re0/resources",
                "endpoint": self.api_re0_resources,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "获取指定 TMDB 条目在 re0.me 的 115 资源列表（只读不扣分）",
                "response_model": mp_schemas.Response[Re0ResourceListResponse],
            },
            {
                "path": "/re0/unlock",
                "endpoint": self.api_re0_unlock,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "仅解锁 re0.me 115 资源并返回分享链接（供预览目录树与选集使用）",
                "response_model": mp_schemas.Response[Re0UnlockResponse],
            },
            {
                "path": "/re0/transfer",
                "endpoint": self.api_re0_transfer,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "解锁并转存单条 re0.me 115 资源（付费资源强制二次确认）",
                "response_model": mp_schemas.Response[Re0TransferResult],
            },
            {
                "path": "/re0/transfer/async",
                "endpoint": self.api_re0_transfer_async,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "提交异步 re0.me 解锁并转存任务（实时时间轴）",
                "response_model": mp_schemas.Response[TransferTaskState],
            },
            {
                "path": "/share/parse",
                "endpoint": self.api_parse_share_links,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "从单条或多行混排文案中提取 115 分享链接与提取码",
                "response_model": mp_schemas.Response[ShareLinkParseResponse],
            },
            {
                "path": "/share/preview",
                "endpoint": self.api_preview_share,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "通过 share_snap 预览 115 分享目录树",
                "response_model": mp_schemas.Response[SharePreviewResponse],
            },
            {
                "path": "/share/transfer",
                "endpoint": self.api_transfer_share,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "执行单条或批量 115 分享链接的整包或选文件转存",
                "response_model": mp_schemas.Response[BatchShareTransferResponse],
            },
            {
                "path": "/share/transfer/async",
                "endpoint": self.api_transfer_share_async,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "提交异步 115 分享链接转存任务（实时时间轴）",
                "response_model": mp_schemas.Response[TransferTaskState],
            },
            {
                "path": "/tasks",
                "endpoint": self.api_list_tasks,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "查询异步转存任务列表与实时进度",
                "response_model": mp_schemas.Response[TaskListResponse],
            },
            {
                "path": "/tasks/{task_id}",
                "endpoint": self.api_get_task,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "查询单个转存任务的实时时间轴步骤",
                "response_model": mp_schemas.Response[TransferTaskState],
            },
            {
                "path": "/tasks/{task_id}/retry",
                "endpoint": self.api_retry_task,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "重试失败的异步转存任务",
                "response_model": mp_schemas.Response[TransferTaskState],
            },
            {
                "path": "/subscribe/run",
                "endpoint": self.api_run_subscribe_sync,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "立即执行一次 MP 订阅自动搜转巡检",
                "response_model": mp_schemas.Response[SubscribeSyncRunResponse],
            },
            {
                "path": "/history",
                "endpoint": self.api_get_history,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "查询转存历史与订阅命中记录",
                "response_model": mp_schemas.Response[HistoryListResponse],
            },
            {
                "path": "/history/clear",
                "endpoint": self.api_clear_history,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "清理历史记录或订阅去重记录",
                "response_model": mp_schemas.Response[ClearHistoryResponse],
            },
        ]

    @eventmanager.register(EventType.SubscribeAdded)
    def on_subscribe_added(self, event: Event) -> None:
        """监听新增订阅事件，在启用实时触发时延迟执行定向搜转。"""
        if not (
            self.get_state()
            and self._cfg.auto_subscribe_enabled
            and self._cfg.auto_subscribe_on_added
        ):
            return
        data = event.event_data if isinstance(event.event_data, dict) else {}
        tmdb_id = data.get("tmdbid") or data.get("media_id")
        tmdb_str = str(tmdb_id).strip() if tmdb_id is not None and str(tmdb_id).strip().isdigit() else None
        self._schedule_once_job(
            job_id="subscribe_added_sync",
            func=lambda tid=tmdb_str: self.run_subscribe_sync_job(only_tmdb_id=tid),
            name=f"{self.plugin_name} 新增订阅即时搜转",
            delay_seconds=5,
        )

    def stop_service(self) -> None:
        """取消未执行的一次性任务并释放 115 客户端缓存。"""
        remove_fn = getattr(scheduler_sdk, "remove_plugin_once_job", None)
        if callable(remove_fn):
            for job_id in ("subscribe_sync_once", "subscribe_added_sync"):
                try:
                    remove_fn(self.__class__.__name__, job_id)
                except Exception:
                    pass
        if self._task_manager is not None:
            self._task_manager.stop()
        if self._p115_service is not None:
            self._p115_service.close()
        with self._data_lock:
            self._unlocked_share_cache.clear()

    # ------------------------------------------------------------------
    # 内部辅助：服务懒初始化、跨插件配置读取、持久化去重与通知
    # ------------------------------------------------------------------

    def _ensure_task_manager(self) -> TransferTaskManager:
        if self._task_manager is None:
            self._task_manager = TransferTaskManager()
        return self._task_manager

    @staticmethod
    def _make_progress_callback(tracker: TaskTimelineTracker):
        def _callback(stage: str, state: str, detail: str) -> None:
            if state == "start":
                tracker.start_step(stage, detail)
            elif state == "update":
                tracker.update_step(stage, detail)
            elif state == "done":
                tracker.complete_step(stage, detail)
            elif state == "skip":
                tracker.skip_step(stage, detail)
            elif state == "fail":
                tracker.fail_step(stage, detail)

        return _callback

    def _ensure_services(self) -> Tuple[Re0WebClient, P115TransferService, SubscribeAutoTransferEngine]:
        if self._re0_client is None:
            self._re0_client = Re0WebClient(self._cfg)
        if self._p115_service is None:
            self._p115_service = P115TransferService(
                self._cfg,
                plugin_config_getter=self._safe_get_other_plugin_config,
            )
        if self._sub_engine is None:
            self._sub_engine = SubscribeAutoTransferEngine(
                self._cfg,
                self._re0_client,
                self._p115_service,
                is_deduped=self._is_deduped,
                record_transfer=self._record_transfer,
                notifier=self._send_notify,
            )
        return self._re0_client, self._p115_service, self._sub_engine

    def _safe_get_other_plugin_config(self, plugin_id: str) -> Dict[str, Any]:
        """只读获取其他插件配置（供复用 P115Disk / P115StrmHelper Cookie）。"""
        try:
            data = self.get_config(plugin_id)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _schedule_once_job(
        self,
        *,
        job_id: str,
        func: Any,
        name: str,
        delay_seconds: int = 3,
    ) -> None:
        add_fn = getattr(scheduler_sdk, "add_plugin_once_job", None)
        if callable(add_fn):
            try:
                add_fn(
                    self.__class__.__name__,
                    job_id,
                    func,
                    name,
                    delay_seconds=delay_seconds,
                )
            except Exception as exc:
                logger.warning(f"【{self.plugin_name}】注册一次性任务 {job_id} 失败: {exc}")

    def _send_notify(self, title: str, text: str) -> None:
        if not self._cfg.notify:
            return
        try:
            self.post_message(
                mtype=MessageType.Plugin,
                title=title,
                text=text,
            )
        except Exception as exc:
            logger.debug(f"【{self.plugin_name}】发送通知失败: {exc}")

    def _load_history_raw(self) -> List[Dict[str, Any]]:
        data = self.get_data(_HISTORY_KEY)
        return list(data) if isinstance(data, list) else []

    def _load_dedup_raw(self) -> Dict[str, Dict[str, Any]]:
        data = self.get_data(_DEDUP_KEY)
        return dict(data) if isinstance(data, dict) else {}

    def _is_deduped(self, media_identity: str, slug: str) -> bool:
        with self._data_lock:
            dedup = self._load_dedup_raw()
        if slug and f"slug:{slug}" in dedup:
            return True
        if media_identity and not slug and f"sub:{media_identity}" in dedup:
            return True
        return False

    def _record_transfer(
        self,
        *,
        source: str,
        title: str,
        media_type: str = "",
        media_identity: str = "",
        slug: str = "",
        share_code: str = "",
        unlock_points: int = 0,
        target_dir: str = "",
        status: str = "success",
        message: str = "",
        organized: bool = False,
        task_id: str = "",
        total_duration_ms: Optional[int] = None,
        steps: Optional[List[TaskStepItem]] = None,
    ) -> TransferHistoryRecord:
        record = TransferHistoryRecord(
            id=uuid.uuid4().hex[:12],
            created_at=datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
            source=source,  # type: ignore[arg-type]
            title=title or share_code or slug or "未命名任务",
            media_type=media_type,
            media_identity=media_identity,
            slug=slug,
            share_code=share_code,
            unlock_points=max(0, int(unlock_points)),
            target_dir=target_dir,
            status=status,  # type: ignore[arg-type]
            message=message,
            organized=bool(organized),
            task_id=task_id,
            total_duration_ms=total_duration_ms,
            steps=[step.model_copy() for step in (steps or [])],
        )
        with self._data_lock:
            history = self._load_history_raw()
            history.insert(0, record.model_dump())
            if len(history) > _MAX_HISTORY_RECORDS:
                history = history[:_MAX_HISTORY_RECORDS]
            self.save_data(_HISTORY_KEY, history)

            if status == "success":
                dedup = self._load_dedup_raw()
                stamp = {
                    "created_at": record.created_at,
                    "share_code": share_code,
                    "target_dir": target_dir,
                    "title": record.title,
                }
                if slug:
                    dedup[f"slug:{slug}"] = stamp
                if media_identity and source == "re0_subscribe":
                    dedup[f"sub:{media_identity}"] = stamp
                if share_code:
                    dedup[f"share:{share_code}"] = stamp
                if len(dedup) > _MAX_DEDUP_RECORDS:
                    # 按插入顺序裁剪最旧键
                    overflow = len(dedup) - _MAX_DEDUP_RECORDS
                    for old_key in list(dedup.keys())[:overflow]:
                        dedup.pop(old_key, None)
                self.save_data(_DEDUP_KEY, dedup)
        return record

    @staticmethod
    def _extract_mp_media_poster(media: Any, tmdb_image_domain: str) -> str:
        """从 MoviePilot MediaInfo 对象提取并规范化海报链接。"""
        raw_poster = ""
        get_poster_fn = getattr(media, "get_poster_image", None)
        if callable(get_poster_fn):
            try:
                raw_poster = str(get_poster_fn() or "").strip()
            except Exception:
                raw_poster = ""
        if not raw_poster:
            raw_poster = str(getattr(media, "poster_path", "") or "").strip()
        return normalize_poster_url(raw_poster, tmdb_image_domain=tmdb_image_domain)

    def _enrich_direct_tmdb_item(
        self,
        item: Re0MediaItem,
        *,
        tmdb_image_domain: str,
    ) -> Re0MediaItem:
        """对直查 TMDB ID 构造的条目调用 MP MediaChain 静默补全片名、封面与简介。"""
        if not item.tmdb_id.isdigit():
            return item
        try:
            from app.chain.media import MediaChain
            from app.schemas import types as mp_types

            media_type_enum = getattr(mp_types, "MediaType", None)
            mtype_arg = None
            if media_type_enum is not None:
                mtype_arg = (
                    getattr(media_type_enum, "TV", None)
                    if item.media_type == "tv"
                    else getattr(media_type_enum, "MOVIE", None)
                )
            media = MediaChain().recognize_media(
                mtype=mtype_arg,
                tmdbid=int(item.tmdb_id),
                cache=True,
            )
        except Exception:
            return item

        if not media:
            return item

        enriched = item.model_copy()
        title = str(getattr(media, "title", "") or "").strip()
        if title:
            enriched.title = title
        original_title = str(getattr(media, "original_title", "") or "").strip()
        if original_title:
            enriched.original_title = original_title
        year = str(getattr(media, "year", "") or "").strip()
        if year:
            enriched.year = year[:4] if len(year) >= 4 else year
        poster = self._extract_mp_media_poster(media, tmdb_image_domain)
        if poster:
            enriched.poster = poster
        overview = str(getattr(media, "overview", "") or "").strip()
        if overview:
            enriched.overview = overview
        return enriched

    def _search_via_mp_mediachain(self, query: str, search_type: str) -> List[Re0MediaItem]:
        """当 re0.me 搜索页未内联结果时，借助 MP 宿主 MediaChain 搜索补全 TMDB 列表。"""
        try:
            from app.chain.media import MediaChain

            _, medias = MediaChain().search(title=query)
        except Exception:
            return []

        tmdb_image_domain, _ = resolve_mp_image_settings()
        items: List[Re0MediaItem] = []
        seen: set[Tuple[str, str]] = set()
        for media in medias or []:
            tmdb_id = getattr(media, "tmdb_id", None) or getattr(media, "media_id", None)
            if tmdb_id is None or not str(tmdb_id).isdigit():
                continue
            raw_type = str(getattr(getattr(media, "type", None), "value", getattr(media, "type", "")) or "").lower()
            mtype = "tv" if raw_type in ("电视剧", "tv", "series") else "movie"
            if search_type == "movie" and mtype != "movie":
                continue
            if search_type == "tv" and mtype != "tv":
                continue
            key = (mtype, str(tmdb_id))
            if key in seen:
                continue
            seen.add(key)
            items.append(
                Re0MediaItem(
                    tmdb_id=str(tmdb_id),
                    media_type=mtype,  # type: ignore[arg-type]
                    media_source="themoviedb",
                    title=str(getattr(media, "title", "") or f"TMDB #{tmdb_id}"),
                    original_title=str(getattr(media, "original_title", "") or ""),
                    year=str(getattr(media, "year", "") or ""),
                    poster=self._extract_mp_media_poster(media, tmdb_image_domain),
                    overview=str(getattr(media, "overview", "") or ""),
                    source_hint="moviepilot_tmdb",
                )
            )
            if len(items) >= 20:
                break
        return items

    def _build_status_data(self) -> PluginStatusData:
        re0_client, p115_service, _ = self._ensure_services()
        cred = p115_service.inspect_credential_status(
            re0_cookie_configured=bool((self._cfg.re0_cookie or "").strip()),
            re0_base_url=self._cfg.normalized_base_url(),
            re0_circuit_open=re0_client.circuit_open,
            re0_circuit_reason=re0_client.circuit_reason,
        )
        with self._data_lock:
            history_count = len(self._load_history_raw())
            dedup_count = len(self._load_dedup_raw())
        return PluginStatusData(
            enabled=self.get_state(),
            plugin_id=self.__class__.__name__,
            plugin_version=self.plugin_version,
            auto_subscribe_enabled=self._cfg.auto_subscribe_enabled,
            auto_max_points=self._cfg.auto_max_points,
            auto_organize=self._cfg.auto_organize,
            sidebar_nav_enabled=self._cfg.sidebar_nav_enabled,
            credentials=cred,
            default_target_dir=self._cfg.normalized_dir(self._cfg.default_target_dir),
            preset_dirs=[PresetDirItem(**item) for item in self._cfg.preset_dirs()],
            history_count=history_count,
            dedup_count=dedup_count,
        )

    def run_subscribe_sync_job(self, only_tmdb_id: Optional[str] = None) -> SubscribeSyncRunResponse:
        """供定时任务与一次性任务调用的订阅自动搜转入口。"""
        _, _, sub_engine = self._ensure_services()
        result = sub_engine.run_sync(only_tmdb_id=only_tmdb_id)
        logger.info(f"【{self.plugin_name}】{result.message}")
        return result

    # ------------------------------------------------------------------
    # MoviePilot V3 后端 API 实现
    # ------------------------------------------------------------------

    def api_get_status(self) -> mp_schemas.Response[PluginStatusData]:
        """返回插件状态、凭据复用来源与预设目录列表。"""
        return mp_schemas.Response(success=True, message="", data=self._build_status_data())

    def api_probe_connections(self) -> mp_schemas.Response[ConfigProbeResponse]:
        """执行 115 与 re0.me 的只读连通性检查。"""
        re0_client, p115_service, _ = self._ensure_services()
        p115_res = p115_service.probe_connection()
        re0_res = re0_client.probe_session()
        return mp_schemas.Response(
            success=True,
            message="",
            data=ConfigProbeResponse(p115=p115_res, re0=re0_res),
        )

    def api_reset_re0_circuit(self) -> mp_schemas.Response[PluginStatusData]:
        """手动解除 re0.me 风控熔断状态。"""
        re0_client, _, _ = self._ensure_services()
        re0_client.reset_circuit()
        return mp_schemas.Response(
            success=True,
            message="已重置 re0.me 熔断状态",
            data=self._build_status_data(),
        )

    def api_re0_search(
        self,
        query: str = "",
        search_type: str = "multi",
        page: int = 1,
    ) -> mp_schemas.Response[Re0SearchResponse]:
        """搜索 re0.me 影视条目；未命中返回 success=True + 空列表。"""
        tmdb_image_domain, prefer_image_proxy = resolve_mp_image_settings()
        keyword = (query or "").strip()
        if not keyword:
            return mp_schemas.Response(
                success=True,
                message="",
                data=Re0SearchResponse(
                    query="",
                    search_type=search_type,
                    items=[],
                    prefer_image_proxy=prefer_image_proxy,
                ),
            )

        re0_client, _, _ = self._ensure_services()
        warning = ""
        used_mp_fallback = False
        try:
            items = re0_client.search_media(keyword, search_type=search_type, page=page)
        except (Re0ChallengeError, Re0AuthError) as exc:
            self._send_notify(f"{self.plugin_name}：re0.me 搜索受阻", str(exc))
            return mp_schemas.Response(success=False, message=str(exc), data=None)
        except Re0Error as exc:
            warning = str(exc)
            items = []

        if not items:
            fallback_items = self._search_via_mp_mediachain(keyword, search_type=search_type)
            if fallback_items:
                items = fallback_items
                used_mp_fallback = True
                if not warning:
                    warning = "已通过 MoviePilot TMDB 检索影视条目，点击条目即可拉取 re0.me 上的 115 资源列表"

        normalized_items: List[Re0MediaItem] = []
        for item in items:
            current = item
            if current.source_hint == "tmdb_id" and not current.poster:
                current = self._enrich_direct_tmdb_item(
                    current,
                    tmdb_image_domain=tmdb_image_domain,
                )
            elif current.poster:
                current = current.model_copy(
                    update={
                        "poster": normalize_poster_url(
                            current.poster,
                            tmdb_image_domain=tmdb_image_domain,
                        )
                    }
                )
            normalized_items.append(current)

        return mp_schemas.Response(
            success=True,
            message="",
            data=Re0SearchResponse(
                query=keyword,
                search_type=search_type,
                items=normalized_items,
                used_mp_fallback=used_mp_fallback,
                prefer_image_proxy=prefer_image_proxy,
                warning=warning,
            ),
        )

    def api_re0_resources(
        self,
        media_type: str,
        tmdb_id: str,
    ) -> mp_schemas.Response[Re0ResourceListResponse]:
        """只读拉取指定 TMDB 作品在 re0.me 的 115 资源列表（绝不自动解锁扣分）。"""
        mtype = (media_type or "").strip().lower()
        tid = (tmdb_id or "").strip()
        if mtype not in ("movie", "tv") or not tid.isdigit():
            return mp_schemas.Response(
                success=False,
                message="参数错误：media_type 必须为 movie 或 tv，tmdb_id 必须为数字",
                data=None,
            )

        tmdb_image_domain, prefer_image_proxy = resolve_mp_image_settings()
        re0_client, _, _ = self._ensure_services()
        detail_media: Optional[Re0MediaItem] = None
        try:
            resources, detail_media = re0_client.get_resources_with_media(mtype, tid)
        except (Re0ChallengeError, Re0AuthError) as exc:
            self._send_notify(f"{self.plugin_name}：re0.me 会话异常", str(exc))
            return mp_schemas.Response(success=False, message=str(exc), data=None)
        except Re0Error as exc:
            return mp_schemas.Response(success=False, message=str(exc), data=None)

        if detail_media is not None and detail_media.poster:
            detail_media = detail_media.model_copy(
                update={
                    "poster": normalize_poster_url(
                        detail_media.poster,
                        tmdb_image_domain=tmdb_image_domain,
                    )
                }
            )

        with self._data_lock:
            dedup = self._load_dedup_raw()
            unlocked_slugs = set(self._unlocked_share_cache.keys())
        for res in resources:
            res.already_transferred = f"slug:{res.slug}" in dedup
            if res.slug in unlocked_slugs:
                res.is_unlocked = True
                res.unlock_points = 0
                if "已解锁" not in res.tags:
                    res.tags.append("已解锁")

        return mp_schemas.Response(
            success=True,
            message="",
            data=Re0ResourceListResponse(
                media_type=mtype,  # type: ignore[arg-type]
                tmdb_id=tid,
                resources=resources,
                media=detail_media,
                prefer_image_proxy=prefer_image_proxy,
            ),
        )

    def api_re0_unlock(
        self,
        payload: Re0UnlockRequest,
    ) -> mp_schemas.Response[Re0UnlockResponse]:
        """仅解锁并提取 re0.me 115 分享链接（不立即转存），用于前端打开文件树选集预览。"""
        re0_client, _, _ = self._ensure_services()
        slug = payload.slug.strip()

        cached: Optional[Re0UnlockOutcome] = None
        if not payload.force_refresh:
            with self._data_lock:
                cached = self._unlocked_share_cache.get(slug)

        if cached is not None:
            parsed_cached = parse_single_share_link(
                cached.share_url,
                receive_code=cached.receive_code,
            )
            return mp_schemas.Response(
                success=True,
                message="已复用本次会话中已解锁的 115 分享链接",
                data=Re0UnlockResponse(
                    status="unlocked",
                    slug=slug,
                    title=payload.title or slug,
                    unlock_points=0,
                    requires_confirmation=False,
                    already_owned=True,
                    share_code=parsed_cached.share_code if parsed_cached else "",
                    share_url=parsed_cached.normalized_url if parsed_cached else cached.share_url,
                    receive_code=parsed_cached.receive_code if parsed_cached else cached.receive_code,
                    detail="已复用缓存链接，可直接浏览文件树选集",
                ),
            )

        if payload.unlock_points > 0 and not payload.confirm_paid:
            return mp_schemas.Response(
                success=True,
                message=f"该资源需要消耗 {payload.unlock_points} 积分，请二次确认后再解锁预览",
                data=Re0UnlockResponse(
                    status="confirmation_required",
                    slug=slug,
                    title=payload.title or slug,
                    unlock_points=payload.unlock_points,
                    requires_confirmation=True,
                    detail="付费积分资源需要显式二次确认后才可解锁预览",
                ),
            )

        try:
            outcome = re0_client.unlock_resource(slug)
        except (Re0ChallengeError, Re0AuthError) as exc:
            self._send_notify(f"{self.plugin_name}：re0.me 解锁受阻", str(exc))
            return mp_schemas.Response(success=False, message=str(exc), data=None)
        except Re0Error as exc:
            return mp_schemas.Response(success=False, message=str(exc), data=None)

        parsed = parse_single_share_link(outcome.share_url, receive_code=outcome.receive_code)
        normalized_outcome = Re0UnlockOutcome(
            share_url=parsed.normalized_url if parsed else outcome.share_url,
            already_owned=outcome.already_owned,
            receive_code=parsed.receive_code if parsed else outcome.receive_code,
        )
        with self._data_lock:
            self._unlocked_share_cache[slug] = normalized_outcome

        spent_points = 0 if outcome.already_owned else payload.unlock_points
        return mp_schemas.Response(
            success=True,
            message="已获取 115 分享链接，正在加载目录树",
            data=Re0UnlockResponse(
                status="unlocked",
                slug=slug,
                title=payload.title or slug,
                unlock_points=spent_points,
                requires_confirmation=False,
                already_owned=outcome.already_owned,
                share_code=parsed.share_code if parsed else "",
                share_url=normalized_outcome.share_url,
                receive_code=normalized_outcome.receive_code,
                detail="解锁成功，可在目录树中勾选剧集或文件后转存",
            ),
        )

    def _submit_re0_transfer_task(self, payload_dict: Dict[str, Any]) -> TransferTaskState:
        """创建并入队一个异步 Re0 解锁转存时间轴任务。"""
        payload = Re0TransferRequest.model_validate(payload_dict)
        re0_client, p115_service, _ = self._ensure_services()
        manager = self._ensure_task_manager()
        resolved_dir = self._cfg.resolve_target_dir(
            category=payload.category or (payload.media_type if payload.media_type != "default" else None),
            override_dir=payload.target_dir,
        )

        steps = [
            ("validate", "积分与参数校验"),
            ("fetch_resource", "检查 re0.me 资源页"),
            ("browser_unlock", "浏览器上下文解锁"),
            ("resolve_folder", "定位 115 目标目录"),
            ("share_snap", "读取 115 分享快照"),
            ("share_receive", "转存至 115 网盘"),
            ("mp_organize", "触发 MP 媒体整理"),
        ]

        def _runner(tracker: TaskTimelineTracker) -> None:
            cb = self._make_progress_callback(tracker)
            tracker.start_step("validate", "校验资源标识、积分权限与目标目录")
            if payload.unlock_points > 0 and not payload.confirm_paid:
                msg = f"付费资源需消耗 {payload.unlock_points} 积分，尚未二次确认"
                tracker.fail_step("validate", msg)
                tracker.set_metadata(message=msg)
                return
            selected_ids = [str(fid).strip() for fid in (payload.file_ids or []) if str(fid).strip()]
            points_note = (
                f"已确认允许消耗 {payload.unlock_points} 积分"
                if payload.unlock_points > 0
                else "免费或已解锁资源（0 积分）"
            )
            sel_note = f" · 选集勾选 {len(selected_ids)} 项" if selected_ids else " · 整包转存"
            tracker.complete_step("validate", f"{points_note}{sel_note} · 目标目录 {resolved_dir}")

            share_url = ""
            receive_code = ""
            already_owned = True if payload.already_owned is None else bool(payload.already_owned)
            if payload.direct_share_url:
                tracker.start_step("fetch_resource", "校验已解锁的 115 分享链接")
                parsed_direct = parse_single_share_link(
                    payload.direct_share_url,
                    receive_code=payload.receive_code,
                )
                if not parsed_direct:
                    msg = "提供的直链不是有效的 115 分享链接"
                    tracker.fail_step("fetch_resource", msg)
                    tracker.set_metadata(message=msg)
                    return
                share_url = parsed_direct.normalized_url
                receive_code = parsed_direct.receive_code
                tracker.complete_step("fetch_resource", f"复用已解锁链接 {parsed_direct.share_code}")
                tracker.skip_step("browser_unlock", "已通过预览解锁获取 115 链接，跳过浏览器解锁")
            else:
                cached_outcome: Optional[Re0UnlockOutcome] = None
                with self._data_lock:
                    cached_outcome = self._unlocked_share_cache.get(payload.slug.strip())
                if cached_outcome is not None:
                    parsed_cached = parse_single_share_link(
                        cached_outcome.share_url,
                        receive_code=cached_outcome.receive_code,
                    )
                    share_url = parsed_cached.normalized_url if parsed_cached else cached_outcome.share_url
                    receive_code = parsed_cached.receive_code if parsed_cached else cached_outcome.receive_code
                    already_owned = True
                    code_hint = parsed_cached.share_code if parsed_cached else "115分享"
                    tracker.start_step("fetch_resource", "命中会话已解锁缓存")
                    tracker.complete_step("fetch_resource", f"复用已解锁链接 {code_hint}")
                    tracker.skip_step("browser_unlock", "已缓存解锁链接，跳过浏览器解锁")
                else:
                    try:
                        outcome = re0_client.unlock_resource(payload.slug, on_progress=cb)
                        share_url = outcome.share_url
                        receive_code = outcome.receive_code
                        already_owned = outcome.already_owned
                        with self._data_lock:
                            self._unlocked_share_cache[payload.slug.strip()] = outcome
                    except (Re0ChallengeError, Re0AuthError) as exc:
                        self._send_notify(f"{self.plugin_name}：re0.me 解锁受阻", str(exc))
                        tracker.set_metadata(message=str(exc))
                        self._record_transfer(
                            source="re0_manual",
                            title=payload.title or payload.slug,
                            media_type=payload.media_type,
                            media_identity=f"themoviedb:{payload.tmdb_id}" if payload.tmdb_id else "",
                            slug=payload.slug,
                            unlock_points=0,
                            target_dir=resolved_dir,
                            status="failed",
                            message=str(exc),
                            organized=False,
                            task_id=tracker.task_id,
                            total_duration_ms=tracker.total_duration_ms(),
                            steps=tracker.snapshot_steps(),
                        )
                        raise
                    except Re0Error as exc:
                        tracker.set_metadata(message=str(exc))
                        self._record_transfer(
                            source="re0_manual",
                            title=payload.title or payload.slug,
                            media_type=payload.media_type,
                            media_identity=f"themoviedb:{payload.tmdb_id}" if payload.tmdb_id else "",
                            slug=payload.slug,
                            unlock_points=0,
                            target_dir=resolved_dir,
                            status="failed",
                            message=str(exc),
                            organized=False,
                            task_id=tracker.task_id,
                            total_duration_ms=tracker.total_duration_ms(),
                            steps=tracker.snapshot_steps(),
                        )
                        raise

            category = payload.category or (
                payload.media_type if payload.media_type != "default" else None
            )
            transfer_res = p115_service.transfer_share(
                share_url,
                receive_code=receive_code,
                file_ids=selected_ids,
                file_names=payload.file_names,
                target_dir=payload.target_dir,
                category=category,
                auto_organize=payload.auto_organize,
                on_progress=cb,
            )
            if not transfer_res.success and transfer_res.error_code == "share_expired":
                with self._data_lock:
                    self._unlocked_share_cache.pop(payload.slug.strip(), None)

            spent_points = 0 if already_owned else payload.unlock_points
            tracker.set_metadata(
                target_dir=transfer_res.target_dir or resolved_dir,
                share_code=transfer_res.share_code,
                unlock_points=spent_points,
                organized=transfer_res.organized,
                message=transfer_res.message,
                share_results=[transfer_res],
            )
            self._record_transfer(
                source="re0_manual",
                title=payload.title or payload.slug,
                media_type=payload.media_type,
                media_identity=f"themoviedb:{payload.tmdb_id}" if payload.tmdb_id else "",
                slug=payload.slug,
                share_code=transfer_res.share_code,
                unlock_points=spent_points,
                target_dir=transfer_res.target_dir or resolved_dir,
                status="success" if transfer_res.success else "failed",
                message=transfer_res.message,
                organized=transfer_res.organized,
                task_id=tracker.task_id,
                total_duration_ms=tracker.total_duration_ms(),
                steps=tracker.snapshot_steps(),
            )

        return manager.submit(
            task_type="re0_transfer",
            title=payload.title or payload.slug,
            steps=steps,
            runner=_runner,
            target_dir=resolved_dir,
            slug=payload.slug,
            unlock_points=payload.unlock_points,
            retry_payload=payload.model_dump(),
            retry_submitter=self._submit_re0_transfer_task,
        )

    def api_re0_transfer_async(
        self,
        payload: Re0TransferRequest,
    ) -> mp_schemas.Response[TransferTaskState]:
        """提交异步 re0.me 解锁并转存任务；付费资源未确认前先返回二次确认状态。"""
        if payload.unlock_points > 0 and not payload.confirm_paid:
            return mp_schemas.Response(
                success=True,
                message=f"该资源需要消耗 {payload.unlock_points} 积分，请二次确认后再解锁转存",
                data=TransferTaskState(
                    task_id="",
                    task_type="re0_transfer",
                    title=payload.title or payload.slug,
                    status="confirmation_required",
                    slug=payload.slug,
                    unlock_points=payload.unlock_points,
                    requires_confirmation=True,
                    message="付费积分资源需要显式二次确认",
                ),
            )
        state = self._submit_re0_transfer_task(payload.model_dump())
        return mp_schemas.Response(
            success=True,
            message="已提交解锁转存任务",
            data=state,
        )

    def _submit_share_transfer_task(self, payload_dict: Dict[str, Any]) -> TransferTaskState:
        """创建并入队一个异步 115 分享链接转存时间轴任务（单条精细步骤 / 批量汇总步骤）。"""
        payload = ShareTransferRequest.model_validate(payload_dict)
        _, p115_service, _ = self._ensure_services()
        manager = self._ensure_task_manager()
        resolved_dir = self._cfg.resolve_target_dir(
            category=payload.category,
            override_dir=payload.target_dir,
        )

        # 预解析用于确定任务标题与单条/批量步骤形态
        pre_targets: List[Tuple[str, str, List[str], str]] = []
        if payload.url and payload.url.strip():
            parsed = parse_single_share_link(payload.url, receive_code=payload.receive_code)
            if parsed:
                pre_targets.append(
                    (parsed.normalized_url, parsed.receive_code, list(payload.file_ids or []), parsed.share_code)
                )
        else:
            parsed_items, _ = extract_115_share_links(payload.text)
            for idx, item in enumerate(parsed_items):
                fids = list(payload.file_ids or []) if len(parsed_items) == 1 and idx == 0 else []
                pre_targets.append((item.normalized_url, item.receive_code, fids, item.share_code))

        is_batch = len(pre_targets) > 1
        title = (
            f"批量 115 分享转存（{len(pre_targets)} 条）"
            if is_batch
            else (f"115 分享 {pre_targets[0][3]}" if pre_targets else "115 分享链接转存")
        )

        if is_batch:
            steps = [
                ("parse_links", "批量提取 115 分享链接"),
                ("resolve_folder", "定位 115 目标目录"),
                ("transfer_batch", "逐条转存至 115 网盘"),
                ("mp_organize", "触发 MP 媒体整理"),
            ]
        else:
            steps = [
                ("parse_links", "提取并校验 115 分享链接"),
                ("resolve_folder", "定位 115 目标目录"),
                ("share_snap", "读取 115 分享快照"),
                ("share_receive", "转存至 115 网盘"),
                ("mp_organize", "触发 MP 媒体整理"),
            ]

        def _runner(tracker: TaskTimelineTracker) -> None:
            tracker.start_step("parse_links", "正在解析 115 分享链接与提取码")
            if not pre_targets:
                msg = "未识别到有效的 115 分享链接（支持 115.com / 115cdn.com / anxia.com）"
                tracker.fail_step("parse_links", msg)
                tracker.set_metadata(message=msg)
                return

            if not is_batch:
                share_url, receive_code, fids, share_code = pre_targets[0]
                code_hint = "已提取访问码" if receive_code else "无访问码"
                sel_hint = f" · 勾选 {len(fids)} 项" if fids else " · 整包转存"
                tracker.complete_step("parse_links", f"分享码 {share_code}（{code_hint}{sel_hint}）")

                cb = self._make_progress_callback(tracker)
                res = p115_service.transfer_share(
                    share_url,
                    receive_code=receive_code,
                    file_ids=fids,
                    file_names=payload.file_names,
                    target_dir=payload.target_dir,
                    category=payload.category,
                    auto_organize=payload.auto_organize,
                    on_progress=cb,
                )
                tracker.set_metadata(
                    target_dir=res.target_dir or resolved_dir,
                    share_code=res.share_code or share_code,
                    organized=res.organized,
                    message=res.message,
                    share_results=[res],
                )
                self._record_transfer(
                    source="share_link",
                    title=f"115 分享 {res.share_code or share_code}",
                    share_code=res.share_code or share_code,
                    target_dir=res.target_dir or resolved_dir,
                    status="success" if res.success else "failed",
                    message=res.message,
                    organized=res.organized,
                    task_id=tracker.task_id,
                    total_duration_ms=tracker.total_duration_ms(),
                    steps=tracker.snapshot_steps(),
                )
                return

            # 批量多链接路径
            tracker.complete_step("parse_links", f"成功识别 {len(pre_targets)} 条 115 分享链接")
            tracker.start_step("resolve_folder", f"解析 115 凭据并定位目录 {resolved_dir}")
            try:
                handle = p115_service.resolve_handle()
                target_cid = p115_service.ensure_target_folder(handle, resolved_dir)
                tracker.complete_step("resolve_folder", f"目标目录 {resolved_dir} (cid={target_cid})")
            except P115ServiceError as exc:
                tracker.fail_step("resolve_folder", str(exc))
                tracker.set_metadata(message=str(exc))
                return

            should_organize = (
                self._cfg.auto_organize if payload.auto_organize is None else bool(payload.auto_organize)
            )
            tracker.start_step("transfer_batch", f"准备依次转存 {len(pre_targets)} 条 115 分享")
            results: List[SingleShareTransferResult] = []
            batch_transferred_names: List[str] = []
            succeeded = 0
            failed = 0
            for idx, (share_url, receive_code, fids, share_code) in enumerate(pre_targets, start=1):
                tracker.update_step(
                    "transfer_batch",
                    f"正在处理第 {idx}/{len(pre_targets)} 条：{share_code}（已成功 {succeeded}，失败 {failed}）",
                )
                # 单条内关闭重复触发整理，批量完成后统一触发一次整理
                res = p115_service.transfer_share(
                    share_url,
                    receive_code=receive_code,
                    file_ids=fids,
                    target_dir=resolved_dir,
                    category=payload.category,
                    auto_organize=False,
                )
                results.append(res)
                if res.success:
                    succeeded += 1
                    batch_transferred_names.extend(res.transferred_names)
                else:
                    failed += 1
                tracker.set_metadata(share_results=results)

            batch_summary = f"批量处理 {len(results)} 条：成功 {succeeded} 条，失败 {failed} 条"
            if failed == len(results):
                tracker.fail_step("transfer_batch", batch_summary)
            else:
                tracker.complete_step("transfer_batch", batch_summary)

            organized = False
            if should_organize and succeeded > 0:
                all_have_names = all(bool(r.transferred_names) for r in results if r.success)
                organize_names = batch_transferred_names if all_have_names else []
                tracker.start_step("mp_organize", f"正在提交 MoviePilot 后台媒体整理（{resolved_dir}）")
                organized = p115_service._maybe_trigger_organize(
                    handle,
                    resolved_dir,
                    True,
                    item_names=organize_names,
                )
                if organized:
                    org_msg = (
                        f"已异步提交 MoviePilot 后台媒体整理（精准定位 {len(set(organize_names))} 项）"
                        if organize_names
                        else f"已异步提交 MoviePilot 后台媒体整理（目录 {resolved_dir}）"
                    )
                else:
                    org_msg = "批量转存已完成；MP 整理交由监控接管"
                tracker.complete_step("mp_organize", org_msg)
            else:
                reason = "批量均失败，跳过整理" if succeeded == 0 else "未开启自动整理，交由现有 MP / P115StrmHelper 监控接管"
                tracker.skip_step("mp_organize", reason)

            tracker.set_metadata(
                target_dir=resolved_dir,
                organized=organized,
                message=batch_summary,
                share_results=results,
            )
            self._record_transfer(
                source="share_link",
                title=title,
                share_code=",".join(r.share_code for r in results[:3] if r.share_code),
                target_dir=resolved_dir,
                status="success" if failed == 0 else "failed",
                message=batch_summary,
                organized=organized,
                task_id=tracker.task_id,
                total_duration_ms=tracker.total_duration_ms(),
                steps=tracker.snapshot_steps(),
            )

        return manager.submit(
            task_type="share_transfer",
            title=title,
            steps=steps,
            runner=_runner,
            target_dir=resolved_dir,
            retry_payload=payload.model_dump(),
            retry_submitter=self._submit_share_transfer_task,
        )

    def api_transfer_share_async(
        self,
        payload: ShareTransferRequest,
    ) -> mp_schemas.Response[TransferTaskState]:
        """提交异步 115 分享链接转存任务并返回初始时间轴状态。"""
        if not (payload.url and payload.url.strip()):
            parsed_items, _ = extract_115_share_links(payload.text)
            if not parsed_items:
                return mp_schemas.Response(
                    success=False,
                    message="未在输入文本中识别到有效的 115 分享链接",
                    data=None,
                )
        elif not parse_single_share_link(payload.url, receive_code=payload.receive_code):
            return mp_schemas.Response(
                success=False,
                message="输入的 URL 不是有效的 115 分享链接（支持 115.com / 115cdn.com / anxia.com）",
                data=None,
            )

        state = self._submit_share_transfer_task(payload.model_dump())
        return mp_schemas.Response(
            success=True,
            message="已提交 115 转存任务",
            data=state,
        )

    def api_list_tasks(self, limit: int = 20) -> mp_schemas.Response[TaskListResponse]:
        """查询当前运行中、排队中与最近完成的异步转存任务。"""
        manager = self._ensure_task_manager()
        running, queued, items = manager.list_tasks(limit=limit)
        return mp_schemas.Response(
            success=True,
            message="",
            data=TaskListResponse(running_count=running, queued_count=queued, items=items),
        )

    def api_get_task(self, task_id: str) -> mp_schemas.Response[TransferTaskState]:
        """查询单个异步任务的实时时间轴步骤详情。"""
        manager = self._ensure_task_manager()
        state = manager.get_task(task_id)
        if state is None:
            return mp_schemas.Response(
                success=False,
                message="任务不存在或已被清理，可在历史记录中查看已完成任务",
                data=None,
            )
        return mp_schemas.Response(success=True, message="", data=state)

    def api_retry_task(self, task_id: str) -> mp_schemas.Response[TransferTaskState]:
        """重新排队执行指定的失败任务。"""
        manager = self._ensure_task_manager()
        new_state = manager.retry(task_id)
        if new_state is None:
            return mp_schemas.Response(
                success=False,
                message="该任务不支持重试或记录已过期",
                data=None,
            )
        return mp_schemas.Response(
            success=True,
            message="已重新加入串行转存队列",
            data=new_state,
        )

    def api_re0_transfer(
        self,
        payload: Re0TransferRequest,
    ) -> mp_schemas.Response[Re0TransferResult]:
        """解锁并转存单条 re0.me 115 资源，付费积分资源强制要求 `confirm_paid=True`。"""
        re0_client, p115_service, _ = self._ensure_services()

        if payload.unlock_points > 0 and not payload.confirm_paid:
            return mp_schemas.Response(
                success=True,
                message=f"该资源需要消耗 {payload.unlock_points} 积分，请二次确认后再解锁转存",
                data=Re0TransferResult(
                    status="confirmation_required",
                    slug=payload.slug,
                    title=payload.title,
                    unlock_points=payload.unlock_points,
                    requires_confirmation=True,
                    detail="付费积分资源需要显式二次确认",
                ),
            )

        if payload.direct_share_url:
            parsed_direct = parse_single_share_link(
                payload.direct_share_url,
                receive_code=payload.receive_code,
            )
            if not parsed_direct:
                return mp_schemas.Response(success=False, message="提供的直链不是有效的 115 分享链接", data=None)
            share_url = parsed_direct.normalized_url
            receive_code = parsed_direct.receive_code
            already_owned = True if payload.already_owned is None else bool(payload.already_owned)
        else:
            try:
                outcome = re0_client.unlock_resource(payload.slug)
                share_url = outcome.share_url
                receive_code = outcome.receive_code
                already_owned = outcome.already_owned
                with self._data_lock:
                    self._unlocked_share_cache[payload.slug.strip()] = outcome
            except (Re0ChallengeError, Re0AuthError) as exc:
                self._send_notify(f"{self.plugin_name}：re0.me 解锁受阻", str(exc))
                return mp_schemas.Response(success=False, message=str(exc), data=None)
            except Re0Error as exc:
                return mp_schemas.Response(success=False, message=str(exc), data=None)

        category = payload.category or (
            payload.media_type if payload.media_type != "default" else None
        )
        transfer_res = p115_service.transfer_share(
            share_url,
            receive_code=receive_code,
            file_ids=payload.file_ids,
            file_names=payload.file_names,
            target_dir=payload.target_dir,
            category=category,
            auto_organize=payload.auto_organize,
        )

        media_identity = (
            f"themoviedb:{payload.tmdb_id}"
            if payload.tmdb_id
            else ""
        )
        spent_points = 0 if already_owned else payload.unlock_points
        self._record_transfer(
            source="re0_manual",
            title=payload.title or payload.slug,
            media_type=payload.media_type,
            media_identity=media_identity,
            slug=payload.slug,
            share_code=transfer_res.share_code,
            unlock_points=spent_points,
            target_dir=transfer_res.target_dir,
            status="success" if transfer_res.success else "failed",
            message=transfer_res.message,
            organized=transfer_res.organized,
        )

        if not transfer_res.success:
            return mp_schemas.Response(
                success=False,
                message=transfer_res.message,
                data=Re0TransferResult(
                    status="failed",
                    slug=payload.slug,
                    title=payload.title,
                    unlock_points=spent_points,
                    already_owned=already_owned,
                    share_code=transfer_res.share_code,
                    target_dir=transfer_res.target_dir,
                    detail=transfer_res.message,
                ),
            )

        return mp_schemas.Response(
            success=True,
            message=transfer_res.message,
            data=Re0TransferResult(
                status="transferred",
                slug=payload.slug,
                title=payload.title,
                unlock_points=spent_points,
                already_owned=already_owned,
                share_code=transfer_res.share_code,
                target_dir=transfer_res.target_dir,
                target_cid=transfer_res.target_cid,
                organized=transfer_res.organized,
                detail=transfer_res.message,
            ),
        )

    def api_parse_share_links(
        self,
        payload: ShareLinkParseRequest,
    ) -> mp_schemas.Response[ShareLinkParseResponse]:
        """从单行或多行混合文案中提取 115 分享链接与提取码。"""
        items, invalid_lines = extract_115_share_links(payload.text)
        return mp_schemas.Response(
            success=True,
            message="",
            data=ShareLinkParseResponse(items=items, invalid_lines=invalid_lines),
        )

    def api_preview_share(
        self,
        payload: SharePreviewRequest,
    ) -> mp_schemas.Response[SharePreviewResponse]:
        """预览单条 115 分享链接的目录文件树。"""
        _, p115_service, _ = self._ensure_services()
        try:
            preview = p115_service.preview_share(
                payload.url,
                receive_code=payload.receive_code,
                cid=payload.cid,
                limit=payload.limit,
                offset=payload.offset,
            )
            return mp_schemas.Response(success=True, message="", data=preview)
        except P115ServiceError as exc:
            return mp_schemas.Response(success=False, message=str(exc), data=None)

    def api_transfer_share(
        self,
        payload: ShareTransferRequest,
    ) -> mp_schemas.Response[BatchShareTransferResponse]:
        """执行单条选文件转存或多行批量 115 分享链接整包转存。"""
        _, p115_service, _ = self._ensure_services()
        targets: List[Tuple[str, str, List[str]]] = []

        if payload.url and payload.url.strip():
            parsed = parse_single_share_link(payload.url, receive_code=payload.receive_code)
            if not parsed:
                return mp_schemas.Response(
                    success=False,
                    message="输入的 URL 不是有效的 115 分享链接（支持 115.com / 115cdn.com / anxia.com）",
                    data=None,
                )
            targets.append((parsed.normalized_url, parsed.receive_code, list(payload.file_ids or [])))
        else:
            parsed_items, _ = extract_115_share_links(payload.text)
            if not parsed_items:
                return mp_schemas.Response(
                    success=False,
                    message="未在输入文本中识别到有效的 115 分享链接",
                    data=None,
                )
            for idx, item in enumerate(parsed_items):
                # 仅在单条链接时应用精确 file_ids，多条批量链接统一整包转存
                fids = list(payload.file_ids or []) if len(parsed_items) == 1 and idx == 0 else []
                targets.append((item.normalized_url, item.receive_code, fids))

        results: List[SingleShareTransferResult] = []
        succeeded = 0
        failed = 0
        for share_url, receive_code, fids in targets:
            res = p115_service.transfer_share(
                share_url,
                receive_code=receive_code,
                file_ids=fids,
                file_names=payload.file_names if len(targets) == 1 else [],
                target_dir=payload.target_dir,
                category=payload.category,
                auto_organize=payload.auto_organize,
            )
            results.append(res)
            if res.success:
                succeeded += 1
            else:
                failed += 1
            self._record_transfer(
                source="share_link",
                title=f"115 分享 {res.share_code}" if res.share_code else "115 分享链接",
                share_code=res.share_code,
                target_dir=res.target_dir,
                status="success" if res.success else "failed",
                message=res.message,
                organized=res.organized,
            )

        summary = f"共处理 {len(results)} 条：成功 {succeeded} 条，失败 {failed} 条"
        return mp_schemas.Response(
            success=(failed == 0),
            message=summary,
            data=BatchShareTransferResponse(
                total=len(results),
                succeeded=succeeded,
                failed=failed,
                results=results,
            ),
        )

    def api_run_subscribe_sync(self) -> mp_schemas.Response[SubscribeSyncRunResponse]:
        """手动立即触发一次 MoviePilot 订阅自动搜转。"""
        result = self.run_subscribe_sync_job()
        return mp_schemas.Response(
            success=not result.circuit_broken,
            message=result.message,
            data=result,
        )

    def api_get_history(
        self,
        limit: int = 50,
        source: str = "",
    ) -> mp_schemas.Response[HistoryListResponse]:
        """分页读取插件历史转存与订阅命中记录。"""
        safe_limit = max(1, min(int(limit), _MAX_HISTORY_RECORDS))
        with self._data_lock:
            raw_items = self._load_history_raw()

        if source:
            raw_items = [item for item in raw_items if item.get("source") == source]

        records = [TransferHistoryRecord.model_validate(item) for item in raw_items[:safe_limit]]
        return mp_schemas.Response(
            success=True,
            message="",
            data=HistoryListResponse(total=len(raw_items), items=records),
        )

    def api_clear_history(
        self,
        payload: Optional[ClearHistoryRequest] = None,
    ) -> mp_schemas.Response[ClearHistoryResponse]:
        """清理历史展示记录和/或订阅幂等去重记录。"""
        req = payload or ClearHistoryRequest()
        with self._data_lock:
            if req.clear_history:
                self.save_data(_HISTORY_KEY, [])
            if req.clear_dedup:
                self.save_data(_DEDUP_KEY, {})
        return mp_schemas.Response(
            success=True,
            message="已清理选定记录",
            data=ClearHistoryResponse(
                cleared_history=bool(req.clear_history),
                cleared_dedup=bool(req.clear_dedup),
            ),
        )
