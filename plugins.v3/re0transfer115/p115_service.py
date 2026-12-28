"""115 网盘凭据复用与分享转存引擎。

凭据解析优先级（与用户确认的设计严格一致）：
1. 优先借用 MoviePilot 中运行中的 `P115Disk`（115网盘储存）运行时 `_client`；
2. 若 `P115Disk` 未初始化或已停用，降级读取 `P115Disk` 配置中的 `cookie`；
3. 其次兼容读取 `P115StrmHelper`（115网盘STRM助手）配置中的 `cookies`；
4. 最后回退到本插件自身预留的 `u115_cookie` 手动兜底项。

所有 115 API 调用通过实例级串行节流锁排队，避免与 P115Disk / P115StrmHelper 并发触发风控。
"""

from __future__ import annotations

import hashlib
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple, Union

from app.sdk.logging import logger

from .config import Re0TransferConfig
from .schemas import (
    CredentialStatus,
    ShareFileNode,
    SharePreviewResponse,
    SingleShareTransferResult,
)
from .share_links import parse_single_share_link


P115SourceKind = Literal[
    "p115disk_runtime",
    "p115disk_config",
    "p115strmhelper_config",
    "manual_cookie",
    "none",
]

SOURCE_LABELS: Dict[P115SourceKind, str] = {
    "p115disk_runtime": "复用 P115Disk 运行时客户端",
    "p115disk_config": "复用 P115Disk 配置 Cookie",
    "p115strmhelper_config": "复用 P115StrmHelper 配置 Cookie",
    "manual_cookie": "使用本插件手动 115 Cookie",
    "none": "未检测到可用 115 凭据",
}

_SHARE_RECEIVE_BATCH_SIZE = 500
_ORGANIZE_STOP_SENTINEL = object()
_ORGANIZE_WORKER_IDLE_TIMEOUT = 30.0
_ORGANIZE_VISIBILITY_RETRY_DELAY = 1.5
_ORGANIZE_LOOSE_FILE_BATCH_THRESHOLD = 5
_ORGANIZE_DIRECT_LOOKUP_LIMIT = 5


def _normalize_item_names(raw_names: Optional[Sequence[str]]) -> List[str]:
    """清理并去重本次转存落入目标目录的顶层条目名称（过滤路径分隔符与非法段）。"""
    cleaned: List[str] = []
    seen: set[str] = set()
    for raw in raw_names or ():
        name = str(raw or "").strip()
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            continue
        if name not in seen:
            seen.add(name)
            cleaned.append(name)
    return cleaned


class P115ServiceError(Exception):
    """115 服务基础异常。"""

    def __init__(self, message: str, error_code: str = "unknown_error") -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass
class ResolvedP115Handle:
    """解析得到的 115 客户端句柄及来源元数据。"""

    client: Any
    source: P115SourceKind
    disk_name: str = "115网盘Plus"
    p115disk_plugin: Any = None
    borrowed: bool = False


def classify_115_error(resp: Any) -> Tuple[str, str]:
    """将 115 API 失败响应归一为可读错误码与安全文案（不含 Cookie）。"""
    if not isinstance(resp, dict):
        return "invalid_response", "115 接口返回了非预期响应"

    errno = str(resp.get("errno") or resp.get("errNo") or resp.get("code") or "").strip()
    raw_msg = str(resp.get("error") or resp.get("message") or resp.get("errMsg") or "").strip()
    lowered = raw_msg.lower()

    if errno in ("99", "990001", "990002") or any(
        token in lowered for token in ("重新登录", "登录失效", "未登录", "cookie", "login")
    ):
        return "cookie_expired", raw_msg or "115 登录态已失效，请检查 P115Disk/Cookie 配置"
    if any(token in lowered for token in ("访问码", "提取码", "密码错误", "receive_code")):
        return "invalid_receive_code", raw_msg or "115 分享提取码错误或缺失"
    if any(
        token in lowered
        for token in ("取消分享", "不存在", "已过期", "失效", "违规", "share not found")
    ):
        return "share_expired", raw_msg or "该 115 分享链接已失效或被取消"
    if any(token in lowered for token in ("已接收", "已存在", "重复", "同名")):
        return "already_received", raw_msg or "目标目录已存在相同分享内容"
    if any(token in lowered for token in ("频繁", "风控", "验证码", "限制", "too many")):
        return "rate_limited", raw_msg or "115 操作过于频繁或触发风控，请增大调用间隔后重试"
    return (f"errno_{errno}" if errno else "transfer_failed"), (raw_msg or "115 接口返回失败")


def _normalize_cid(raw_cid: Union[str, int, None]) -> Tuple[int, str]:
    """将 115 目录 ID 安全转为任意精度 Python int 与精确字符串（防 JS 64 位精度丢失）。"""
    text = str(raw_cid if raw_cid is not None else "0").strip()
    if not text or text == "0":
        return 0, "0"
    if not text.isdigit():
        raise P115ServiceError(f"无效的 115 目录 ID：{text}", error_code="invalid_cid")
    val = int(text)
    return val, str(val)


def _non_zero_id(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    return text if text and text != "0" else ""


def _extract_file_node(item: Dict[str, Any]) -> Optional[ShareFileNode]:
    """从 115 `share_snap` / `share_snap_app` 单项字典构造 `ShareFileNode`。

    完整兼容 115 三套返回结构：
    1. Web `share_snap`: 目录 `{cid, pid, n, fc=0}`，文件 `{fid, cid, n, s, sha}`
    2. App `share_snap_app`: 目录 `{fid, pid, fn, fc="0"}`，文件 `{fid, pid, fn, fs, fc="1", sha1}`
    3. App2: `{file_id|category_id, file_name|category_name, file_category, file_size}`
    """
    if not isinstance(item, dict):
        return None

    name = str(
        item.get("n")
        or item.get("fn")
        or item.get("name")
        or item.get("file_name")
        or item.get("category_name")
        or ""
    ).strip()
    if not name:
        return None

    fid_str = _non_zero_id(item.get("fid") or item.get("file_id"))
    cid_str = _non_zero_id(item.get("cid") or item.get("category_id"))
    pid_str = _non_zero_id(item.get("pid") or item.get("parent_id"))
    id_str = _non_zero_id(item.get("id"))
    sha_str = str(item.get("sha") or item.get("sha1") or item.get("file_sha1") or "").strip()

    # 按 p115client 规则判定目录或文件
    if "is_dir" in item and item.get("is_dir") is not None:
        is_dir = bool(item.get("is_dir"))
    elif "fc" in item and str(item.get("fc")).strip() != "":
        try:
            is_dir = int(str(item.get("fc")).strip()) == 0
        except ValueError:
            is_dir = not bool(fid_str)
    elif "file_category" in item and str(item.get("file_category")).strip() != "":
        try:
            is_dir = int(str(item.get("file_category")).strip()) == 0
        except ValueError:
            is_dir = not bool(fid_str)
    elif sha_str:
        is_dir = False
    elif "fn" in item:
        is_dir = not bool(item.get("fs") or item.get("s"))
    else:
        # Web 格式：文件有非零 fid，目录仅 cid 无 fid
        is_dir = (not fid_str) and bool(cid_str)

    if is_dir:
        # App 格式目录 ID 在 fid，Web 格式目录 ID 在 cid
        dir_id = (fid_str or cid_str or id_str) if "fn" in item else (cid_str or fid_str or id_str)
        file_id = dir_id
        node_cid = dir_id
    else:
        file_id = fid_str or id_str or cid_str
        node_cid = cid_str or pid_str

    if not file_id:
        return None

    try:
        raw_size = item.get("s")
        if raw_size is None:
            raw_size = item.get("fs")
        if raw_size is None:
            raw_size = item.get("file_size")
        if raw_size is None:
            raw_size = item.get("size")
        size = int(raw_size or 0)
    except (TypeError, ValueError):
        size = 0

    return ShareFileNode(
        file_id=file_id,
        name=name,
        is_dir=is_dir,
        size=max(0, size),
        cid=node_cid,
        sha1=sha_str,
    )


class P115TransferService:
    """负责 115 凭据自动复用、节流控制、分享目录树预览、转存与可选 MP 整理触发。"""

    def __init__(
        self,
        config: Re0TransferConfig,
        *,
        plugin_config_getter: Optional[Callable[[str], Any]] = None,
        running_plugins_getter: Optional[Callable[[], Dict[str, Any]]] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
        organize_trigger: Optional[Callable[[str, str], bool]] = None,
    ) -> None:
        self._config = config
        self._plugin_config_getter = plugin_config_getter
        self._running_plugins_getter = running_plugins_getter
        self._client_factory = client_factory
        self._organize_trigger = organize_trigger

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._last_call_ts: float = 0.0

        self._owned_client: Any = None
        self._owned_cookie_hash: str = ""
        self._owned_source: P115SourceKind = "none"

        # 独立后台媒体整理派发队列：避免 MP 目录递归扫描（叠加 P115Disk 2s/次限流）阻塞转存时间轴与串行队列
        self._organize_lock = threading.Lock()
        self._organize_queue: "queue.Queue[Any]" = queue.Queue()
        self._organize_worker: Optional[threading.Thread] = None
        self._organize_pending_keys: set[Tuple[str, str, Tuple[str, ...]]] = set()
        self._organize_stopping = False

    def update_config(self, config: Re0TransferConfig) -> None:
        """热更新配置。"""
        with self._lock:
            self._config = config
            self._stop_event.clear()
        with self._organize_lock:
            self._organize_stopping = False

    def close(self) -> None:
        """停止在途等待、后台整理派发线程并释放自建客户端缓存（绝不关闭借用的 P115Disk 客户端）。"""
        self._stop_event.set()
        with self._organize_lock:
            self._organize_stopping = True
            self._organize_pending_keys.clear()
            org_worker = self._organize_worker
            if org_worker is not None and org_worker.is_alive():
                self._organize_queue.put(_ORGANIZE_STOP_SENTINEL)
        if (
            org_worker is not None
            and org_worker.is_alive()
            and org_worker is not threading.current_thread()
        ):
            org_worker.join(timeout=3.0)
        with self._organize_lock:
            if self._organize_worker is not None and not self._organize_worker.is_alive():
                self._organize_worker = None
        with self._lock:
            if self._owned_client is not None:
                close_fn = getattr(self._owned_client, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
            self._owned_client = None
            self._owned_cookie_hash = ""
            self._owned_source = "none"

    def wait_organize_idle(self, timeout: float = 5.0) -> bool:
        """等待后台 MP 整理派发队列清空（供单元测试使用）。"""
        deadline = time.monotonic() + max(0.1, float(timeout))
        while time.monotonic() < deadline:
            if self._organize_queue.unfinished_tasks == 0:
                return True
            time.sleep(0.02)
        return self._organize_queue.unfinished_tasks == 0

    def _get_running_plugins(self) -> Dict[str, Any]:
        if self._running_plugins_getter is not None:
            return self._running_plugins_getter() or {}
        try:
            from app.sdk.plugin import PluginManager

            running = PluginManager().running_plugins
            return running if isinstance(running, dict) else {}
        except Exception:
            return {}

    def _get_plugin_config(self, plugin_id: str) -> Dict[str, Any]:
        if not plugin_id:
            return {}
        if self._plugin_config_getter is not None:
            data = self._plugin_config_getter(plugin_id)
            return data if isinstance(data, dict) else {}
        return {}

    def _find_p115disk_runtime(self) -> Tuple[Optional[Any], str]:
        """在运行中的插件中查找 P115Disk 实例（兼容虚拟分身）。"""
        running = self._get_running_plugins()
        target_id = (self._config.p115disk_plugin_id or "P115Disk").strip()
        candidates: List[Any] = []
        if target_id in running:
            candidates.append(running[target_id])
        for pid, plugin in running.items():
            if pid == target_id:
                continue
            source_id = getattr(plugin, "plugin_source_id", None)
            if source_id == target_id or pid.lower() == target_id.lower():
                candidates.append(plugin)

        for plugin in candidates:
            try:
                is_ready = bool(plugin.get_state()) if hasattr(plugin, "get_state") else True
            except Exception:
                is_ready = False
            client = getattr(plugin, "_client", None)
            if is_ready and client is not None:
                disk_name = str(getattr(plugin, "_disk_name", None) or "115网盘Plus")
                return plugin, disk_name
        return None, "115网盘Plus"

    def _build_client_from_cookie(self, cookie: str) -> Any:
        if self._client_factory is not None:
            return self._client_factory(cookie)
        try:
            from p115client import P115Client
        except ImportError as exc:
            raise P115ServiceError(
                "当前环境未安装 p115client，请确认已在 MoviePilot V3 宿主中安装本插件依赖或 P115Disk",
                error_code="missing_p115client",
            ) from exc
        return P115Client(cookie)

    def _get_or_create_owned_client(self, cookie: str, source: P115SourceKind) -> ResolvedP115Handle:
        clean_cookie = cookie.strip()
        cookie_hash = hashlib.sha256(clean_cookie.encode("utf-8")).hexdigest()
        if (
            self._owned_client is not None
            and self._owned_cookie_hash == cookie_hash
            and self._owned_source == source
        ):
            return ResolvedP115Handle(
                client=self._owned_client,
                source=source,
                borrowed=False,
            )

        client = self._build_client_from_cookie(clean_cookie)
        self._owned_client = client
        self._owned_cookie_hash = cookie_hash
        self._owned_source = source
        return ResolvedP115Handle(client=client, source=source, borrowed=False)

    def resolve_handle(self) -> ResolvedP115Handle:
        """按优先级解析当前可用的 115 客户端。"""
        # 1. 优先复用 P115Disk 运行时客户端
        if self._config.reuse_p115disk:
            p115disk_plugin, disk_name = self._find_p115disk_runtime()
            if p115disk_plugin is not None:
                return ResolvedP115Handle(
                    client=getattr(p115disk_plugin, "_client"),
                    source="p115disk_runtime",
                    disk_name=disk_name,
                    p115disk_plugin=p115disk_plugin,
                    borrowed=True,
                )

            # 2. 降级读取 P115Disk 持久化配置中的 cookie（单数键）
            p115disk_cfg = self._get_plugin_config(self._config.p115disk_plugin_id or "P115Disk")
            p115disk_cookie = str(p115disk_cfg.get("cookie") or "").strip()
            if p115disk_cookie:
                return self._get_or_create_owned_client(p115disk_cookie, "p115disk_config")

        # 3. 兼容读取 P115StrmHelper 配置中的 cookies（复数键）
        if self._config.reuse_p115strmhelper:
            strm_cfg = self._get_plugin_config(
                self._config.p115strmhelper_plugin_id or "P115StrmHelper"
            )
            strm_cookie = str(strm_cfg.get("cookies") or strm_cfg.get("cookie") or "").strip()
            if strm_cookie:
                return self._get_or_create_owned_client(strm_cookie, "p115strmhelper_config")

        # 4. 本插件手动 Cookie 兜底
        manual_cookie = (self._config.u115_cookie or "").strip()
        if manual_cookie:
            return self._get_or_create_owned_client(manual_cookie, "manual_cookie")

        raise P115ServiceError(
            "未检测到可用 115 凭据：请启用并配置 P115Disk / P115StrmHelper，或在插件设置中填写 115 Cookie",
            error_code="missing_credentials",
        )

    def inspect_credential_status(
        self,
        *,
        re0_cookie_configured: bool,
        re0_base_url: str,
        re0_circuit_open: bool,
        re0_circuit_reason: str,
    ) -> CredentialStatus:
        """检测 115 凭据可用性与复用来源（不触发任何远端网络请求，不暴露 Cookie 明文）。"""
        source: P115SourceKind = "none"
        disk_name = "115网盘Plus"
        ready = False

        if self._config.reuse_p115disk:
            p115disk_plugin, detected_disk = self._find_p115disk_runtime()
            if p115disk_plugin is not None:
                source = "p115disk_runtime"
                disk_name = detected_disk
                ready = True
            else:
                p115disk_cfg = self._get_plugin_config(self._config.p115disk_plugin_id or "P115Disk")
                if str(p115disk_cfg.get("cookie") or "").strip():
                    source = "p115disk_config"
                    ready = True

        if not ready and self._config.reuse_p115strmhelper:
            strm_cfg = self._get_plugin_config(
                self._config.p115strmhelper_plugin_id or "P115StrmHelper"
            )
            if str(strm_cfg.get("cookies") or strm_cfg.get("cookie") or "").strip():
                source = "p115strmhelper_config"
                ready = True

        if not ready and (self._config.u115_cookie or "").strip():
            source = "manual_cookie"
            ready = True

        return CredentialStatus(
            p115_ready=ready,
            p115_source=source,
            p115_source_label=SOURCE_LABELS[source],
            p115_disk_name=disk_name,
            re0_cookie_configured=re0_cookie_configured,
            re0_base_url=re0_base_url,
            re0_circuit_open=re0_circuit_open,
            re0_circuit_reason=re0_circuit_reason,
        )

    def _throttled(self, fn: Callable[[], Any]) -> Any:
        """在实例级锁内执行 115 API 调用，确保请求间隔不低于配置阈值。"""
        with self._lock:
            if self._stop_event.is_set():
                raise P115ServiceError("插件正在停止，已中止 115 操作", error_code="stopping")
            interval = float(self._config.p115_request_interval or 0.0)
            elapsed = time.monotonic() - self._last_call_ts
            if self._last_call_ts > 0 and interval > elapsed:
                wait_seconds = interval - elapsed
                if self._stop_event.wait(timeout=wait_seconds):
                    raise P115ServiceError("插件正在停止，已取消等待", error_code="stopping")
            try:
                return fn()
            finally:
                self._last_call_ts = time.monotonic()

    def ensure_target_folder(self, handle: ResolvedP115Handle, target_dir: str) -> int:
        """将 115 POSIX 路径解析为目标文件夹 `cid`，不存在时递归创建。"""
        normalized = self._config.normalized_dir(target_dir)
        if normalized == "/":
            return 0

        # 优先复用 P115Disk 自身的 get_folder，复用并刷新其内部目录缓存
        if handle.p115disk_plugin is not None and hasattr(handle.p115disk_plugin, "get_folder"):
            try:
                folder_item = handle.p115disk_plugin.get_folder(
                    handle.disk_name, Path(normalized)
                )
                if folder_item and getattr(folder_item, "fileid", None) is not None:
                    return int(folder_item.fileid)
            except Exception:
                # 降级到直接通过 client 解析，不因 P115Disk 缓存异常中断转存
                pass

        client = handle.client
        # 先尝试直接按完整路径查 ID
        if hasattr(client, "fs_dir_getid"):
            try:
                resp = self._throttled(lambda: client.fs_dir_getid(normalized))
                if isinstance(resp, dict) and resp.get("state") and int(resp.get("id") or 0) > 0:
                    return int(resp["id"])
            except Exception:
                pass

        # 逐级定位或创建目录
        parts = [p for p in normalized.strip("/").split("/") if p]
        current_cid = 0
        current_path = ""
        for part in parts:
            current_path = f"{current_path}/{part}"
            found_cid: Optional[int] = None
            if hasattr(client, "fs_dir_getid"):
                try:
                    resp = self._throttled(lambda p=current_path: client.fs_dir_getid(p))
                    if isinstance(resp, dict) and resp.get("state") and int(resp.get("id") or 0) > 0:
                        found_cid = int(resp["id"])
                except Exception:
                    pass
            if found_cid is not None:
                current_cid = found_cid
                continue

            if not hasattr(client, "fs_mkdir"):
                raise P115ServiceError(
                    f"无法自动创建 115 目录 {current_path}：客户端缺少 fs_mkdir 方法",
                    error_code="mkdir_unsupported",
                )
            mk_resp = self._throttled(
                lambda pid=current_cid, cname=part: client.fs_mkdir({"pid": pid, "cname": cname})
            )
            if not isinstance(mk_resp, dict) or not mk_resp.get("state"):
                code, msg = classify_115_error(mk_resp)
                raise P115ServiceError(f"创建 115 目录 {current_path} 失败：{msg}", error_code=code)
            new_cid = mk_resp.get("cid") or mk_resp.get("file_id") or mk_resp.get("id")
            if new_cid is None:
                raise P115ServiceError(
                    f"创建 115 目录 {current_path} 成功但未返回目录 ID",
                    error_code="mkdir_no_cid",
                )
            current_cid = int(new_cid)

        return current_cid

    def _call_share_snap(
        self,
        handle: ResolvedP115Handle,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        """调用 115 分享快照接口；Web 端返回空列表时自动尝试 `share_snap_app` 兜底。"""
        resp = self._throttled(lambda: handle.client.share_snap(payload))
        if not isinstance(resp, dict) or not resp.get("state"):
            code, msg = classify_115_error(resp)
            # 若 web 端失败但具备 share_snap_app，且非明确访问码/失效错误，可尝试 app 端
            if (
                code not in ("invalid_receive_code", "share_expired", "cookie_expired")
                and hasattr(handle.client, "share_snap_app")
            ):
                try:
                    app_resp = self._throttled(lambda: handle.client.share_snap_app(payload))
                    if isinstance(app_resp, dict) and app_resp.get("state"):
                        return app_resp
                except Exception:
                    pass
            raise P115ServiceError(msg, error_code=code)

        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        raw_list = data.get("list") if isinstance(data.get("list"), list) else []
        if not raw_list and int(payload.get("offset") or 0) == 0 and hasattr(handle.client, "share_snap_app"):
            shareinfo = data.get("shareinfo") if isinstance(data.get("shareinfo"), dict) else {}
            forbid_reason = str(shareinfo.get("forbid_reason") or "").strip()
            if not forbid_reason:
                try:
                    app_resp = self._throttled(lambda: handle.client.share_snap_app(payload))
                    if isinstance(app_resp, dict) and app_resp.get("state"):
                        app_data = app_resp.get("data") if isinstance(app_resp.get("data"), dict) else {}
                        if isinstance(app_data.get("list"), list) and app_data["list"]:
                            return app_resp
                except Exception:
                    pass

        return resp

    def preview_share(
        self,
        url: str,
        *,
        receive_code: str = "",
        cid: Union[str, int] = "0",
        limit: int = 200,
        offset: int = 0,
    ) -> SharePreviewResponse:
        """通过 `share_snap` 预览 115 分享链接的目录树与元信息（不执行转存）。"""
        parsed = parse_single_share_link(url, receive_code=receive_code)
        if not parsed:
            raise P115ServiceError("无效的 115 分享链接", error_code="invalid_share_url")

        cid_int, cid_str = _normalize_cid(cid)
        handle = self.resolve_handle()
        payload = {
            "share_code": parsed.share_code,
            "receive_code": parsed.receive_code,
            "cid": cid_int,
            "limit": int(limit),
            "offset": max(0, int(offset)),
        }
        resp = self._call_share_snap(handle, payload)

        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        shareinfo = data.get("shareinfo") if isinstance(data.get("shareinfo"), dict) else {}
        raw_list = data.get("list") if isinstance(data.get("list"), list) else []

        if not raw_list:
            forbid_reason = str(shareinfo.get("forbid_reason") or "").strip()
            if forbid_reason:
                raise P115ServiceError(f"115 分享不可访问：{forbid_reason}", error_code="share_forbidden")
            share_state = shareinfo.get("share_state")
            if share_state is not None and str(share_state).strip() not in ("", "1"):
                raise P115ServiceError(
                    f"115 分享当前不可访问（share_state={share_state}），可能审核中、已取消或已失效",
                    error_code="share_unavailable",
                )

        nodes: List[ShareFileNode] = []
        for entry in raw_list:
            node = _extract_file_node(entry)
            if node:
                nodes.append(node)

        if not nodes:
            first_keys = sorted(raw_list[0].keys()) if raw_list and isinstance(raw_list[0], dict) else []
            logger.warning(
                f"【Re0Transfer115】115 share_snap 返回空展示列表: share_code={parsed.share_code}, "
                f"cid={cid_str}, offset={offset}, count={data.get('count')}, "
                f"raw_list_len={len(raw_list)}, first_item_keys={first_keys}, "
                f"share_state={shareinfo.get('share_state')}"
            )

        raw_count = data.get("count")
        if raw_count is None and cid_int == 0:
            raw_count = shareinfo.get("file_count")
        try:
            total_count = int(raw_count) if raw_count is not None else len(nodes)
        except (TypeError, ValueError):
            total_count = len(nodes)
        try:
            total_size = int(shareinfo.get("file_size") or 0)
        except (TypeError, ValueError):
            total_size = 0

        safe_count = max(0, total_count)
        return SharePreviewResponse(
            share_code=parsed.share_code,
            receive_code=parsed.receive_code,
            share_title=str(shareinfo.get("share_title") or ""),
            total_size=max(0, total_size),
            total_count=safe_count,
            current_cid=cid_str,
            offset=max(0, int(offset)),
            has_more=bool(nodes) and (max(0, int(offset)) + len(nodes) < safe_count),
            items=nodes,
        )

    def _collect_root_nodes(
        self,
        handle: ResolvedP115Handle,
        share_code: str,
        receive_code: str,
    ) -> List[ShareFileNode]:
        """分页拉取分享根目录的全部顶层节点（保留 file_id 与名称），供整包转存与精准触发整理使用。"""
        collected: List[ShareFileNode] = []
        seen: set[str] = set()
        offset = 0
        page_size = 200

        while True:
            payload = {
                "share_code": share_code,
                "receive_code": receive_code,
                "cid": 0,
                "limit": page_size,
                "offset": offset,
            }
            resp = self._call_share_snap(handle, payload)

            data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
            raw_list = data.get("list") if isinstance(data.get("list"), list) else []
            for entry in raw_list:
                node = _extract_file_node(entry)
                if node and node.file_id not in seen:
                    seen.add(node.file_id)
                    collected.append(node)

            try:
                total = int(data.get("count") or len(collected))
            except (TypeError, ValueError):
                total = len(collected)

            offset += len(raw_list)
            if not raw_list or offset >= total:
                break

        return collected

    def _collect_root_file_ids(
        self,
        handle: ResolvedP115Handle,
        share_code: str,
        receive_code: str,
    ) -> List[str]:
        """分页拉取分享根目录的全部顶层 `file_id`，供整包转存使用。"""
        return [node.file_id for node in self._collect_root_nodes(handle, share_code, receive_code)]

    def _ensure_organize_worker_locked(self) -> None:
        if self._organize_worker is None or not self._organize_worker.is_alive():
            self._organize_worker = threading.Thread(
                target=self._organize_worker_loop,
                name="re0transfer115-mp-organize",
                daemon=True,
            )
            self._organize_worker.start()

    def _organize_worker_loop(self) -> None:
        while True:
            try:
                job = self._organize_queue.get(timeout=_ORGANIZE_WORKER_IDLE_TIMEOUT)
            except queue.Empty:
                with self._organize_lock:
                    if not self._organize_queue.empty():
                        continue
                    self._organize_worker = None
                    return

            if job is _ORGANIZE_STOP_SENTINEL:
                self._organize_queue.task_done()
                return

            disk_name, target_dir, item_names = job
            with self._organize_lock:
                self._organize_pending_keys.discard(job)
                stopping = self._organize_stopping
            try:
                if not stopping and not self._stop_event.is_set():
                    self._execute_organize_job(disk_name, target_dir, item_names)
            except Exception as exc:
                logger.warning(
                    f"【Re0Transfer115】后台触发 MoviePilot 媒体整理异常（{disk_name}:{target_dir}）: {exc}"
                )
            finally:
                self._organize_queue.task_done()

    def _resolve_organize_targets(
        self,
        storage_chain: Any,
        disk_name: str,
        target_dir: str,
        dir_item: Any,
        item_names: Tuple[str, ...],
    ) -> List[Any]:
        """定位本次新增转存的精确 FileItem 列表，避免对公共接收目录下所有历史子目录做全量递归扫描。"""
        if not item_names:
            return [dir_item]

        wanted = set(item_names)
        children: Optional[List[Any]] = None
        matched: List[Any] = []

        list_fn = getattr(storage_chain, "list_files", None)
        if callable(list_fn):
            try:
                raw_children = list_fn(dir_item, recursion=False)
                if raw_children is not None:
                    children = list(raw_children)
                    matched = [
                        child
                        for child in children
                        if (str(getattr(child, "name", "") or "").strip()) in wanted
                    ]
                    # 115 转存成功后云端列表可能存在短暂最终一致性延迟，未命中时轻量重试一次
                    if not matched and not self._stop_event.is_set():
                        if not self._stop_event.wait(timeout=_ORGANIZE_VISIBILITY_RETRY_DELAY):
                            retry_children = list_fn(dir_item, recursion=False)
                            if retry_children is not None:
                                children = list(retry_children)
                                matched = [
                                    child
                                    for child in children
                                    if (str(getattr(child, "name", "") or "").strip()) in wanted
                                ]
            except Exception as exc:
                logger.debug(f"【Re0Transfer115】非递归列举 {disk_name}:{target_dir} 失败，尝试回退: {exc}")

        # 若存储不支持 list_files 或列举异常，对少量条目直接按精确路径查询
        if children is None and len(item_names) <= _ORGANIZE_DIRECT_LOOKUP_LIMIT:
            for name in item_names:
                if self._stop_event.is_set():
                    break
                try:
                    child_item = storage_chain.get_file_item(
                        storage=disk_name,
                        path=Path(target_dir) / name,
                    )
                    if child_item:
                        matched.append(child_item)
                except Exception:
                    continue

        if not matched:
            return [dir_item]

        # 若接收目录中没有其他无关子目录且本次落盘为大量散落文件，直接整理目录一次（避免 N 次单文件父目录列举）
        if children is not None:
            other_dirs = [
                child
                for child in children
                if getattr(child, "type", "") == "dir"
                and (str(getattr(child, "name", "") or "").strip()) not in wanted
            ]
            matched_files = [item for item in matched if getattr(item, "type", "") != "dir"]
            if not other_dirs and len(matched_files) > _ORGANIZE_LOOSE_FILE_BATCH_THRESHOLD:
                return [dir_item]

        # 目录优先、文件在后，保持可预测的触发顺序
        matched_dirs = [item for item in matched if getattr(item, "type", "") == "dir"]
        matched_non_dirs = [item for item in matched if getattr(item, "type", "") != "dir"]
        return matched_dirs + matched_non_dirs

    def _execute_organize_job(
        self,
        disk_name: str,
        target_dir: str,
        item_names: Tuple[str, ...],
    ) -> bool:
        """在独立后台线程内执行 MoviePilot 媒体整理触发。"""
        if self._organize_trigger is not None:
            try:
                return bool(self._organize_trigger(disk_name, target_dir))
            except Exception as exc:
                logger.warning(f"【Re0Transfer115】自定义整理回调异常（{disk_name}:{target_dir}）: {exc}")
                return False

        started = time.monotonic()
        try:
            from app.chain.storage import StorageChain
            from app.chain.transfer import TransferChain

            storage_chain = StorageChain()
            transfer_chain = TransferChain()
            dir_item = storage_chain.get_file_item(
                storage=disk_name,
                path=Path(target_dir),
            )
            if not dir_item:
                logger.warning(
                    f"【Re0Transfer115】后台触发 MP 媒体整理跳过：未找到目录 {disk_name}:{target_dir}"
                )
                return False

            targets = self._resolve_organize_targets(
                storage_chain,
                disk_name,
                target_dir,
                dir_item,
                item_names,
            )
            triggered = 0
            for target_item in targets:
                if self._stop_event.is_set():
                    break
                res = transfer_chain.do_transfer(fileitem=target_item)
                triggered += 1
                if isinstance(res, tuple) and len(res) >= 2 and res[0] is False:
                    target_path = getattr(target_item, "path", target_dir)
                    logger.warning(
                        f"【Re0Transfer115】MP 媒体整理返回未完成（{disk_name}:{target_path}）：{res[1]}"
                    )

            elapsed = time.monotonic() - started
            scope_desc = (
                f"{len(targets)} 个精确目标"
                if targets and targets[0] is not dir_item
                else f"目录 {target_dir}"
            )
            logger.info(
                f"【Re0Transfer115】后台已触发 MP 媒体整理（{disk_name} · {scope_desc}，"
                f"调用 {triggered} 次，耗时 {elapsed:.2f}s）"
            )
            return triggered > 0
        except Exception as exc:
            elapsed = time.monotonic() - started
            logger.warning(
                f"【Re0Transfer115】后台触发 MP 媒体整理失败（{disk_name}:{target_dir}，"
                f"耗时 {elapsed:.2f}s）: {exc}"
            )
            return False

    def _maybe_trigger_organize(
        self,
        handle: ResolvedP115Handle,
        target_dir: str,
        should_organize: bool,
        *,
        item_names: Optional[Sequence[str]] = None,
    ) -> bool:
        """按开关异步派发 MoviePilot 媒体整理，避免同步目录扫描阻塞转存时间轴与串行队列。"""
        if not should_organize or self._stop_event.is_set():
            return False

        # 无外部注入回调时，先做零 I/O 模块存在性检查，宿主机缺少链模块时立刻返回 False
        if self._organize_trigger is None:
            try:
                from app.chain.storage import StorageChain  # noqa: F401
                from app.chain.transfer import TransferChain  # noqa: F401
            except Exception:
                return False

        normalized_dir = self._config.normalized_dir(target_dir)
        clean_names = tuple(_normalize_item_names(item_names))
        job_key = (handle.disk_name, normalized_dir, clean_names)

        with self._organize_lock:
            if self._organize_stopping or self._stop_event.is_set():
                return False
            if job_key not in self._organize_pending_keys:
                self._organize_pending_keys.add(job_key)
                self._ensure_organize_worker_locked()
                self._organize_queue.put(job_key)
        return True

    def transfer_share(
        self,
        url: str,
        *,
        receive_code: str = "",
        file_ids: Optional[List[str]] = None,
        file_names: Optional[List[str]] = None,
        target_dir: Optional[str] = None,
        category: Optional[str] = None,
        auto_organize: Optional[bool] = None,
        on_progress: Optional[Callable[[str, str, str], None]] = None,
    ) -> SingleShareTransferResult:
        """执行单条 115 分享链接的整包或勾选子文件转存。

        `on_progress(stage, state, detail)` 可选回调：
        - `stage`: `"resolve_folder" | "share_snap" | "share_receive" | "mp_organize"`
        - `state`: `"start" | "update" | "done" | "skip" | "fail"`
        """
        def _emit(stage: str, state: str, detail: str) -> None:
            if on_progress is not None:
                on_progress(stage, state, detail)

        parsed = parse_single_share_link(url, receive_code=receive_code)
        if not parsed:
            _emit("resolve_folder", "fail", "无效的 115 分享链接")
            return SingleShareTransferResult(
                success=False,
                error_code="invalid_share_url",
                message="无效的 115 分享链接",
            )

        resolved_dir = self._config.resolve_target_dir(
            category=category,
            override_dir=target_dir,
        )
        should_organize = (
            self._config.auto_organize if auto_organize is None else bool(auto_organize)
        )

        current_stage = "resolve_folder"
        try:
            _emit("resolve_folder", "start", f"解析 115 凭据并定位目录 {resolved_dir}")
            handle = self.resolve_handle()
            source_label = SOURCE_LABELS.get(handle.source, handle.source)
            _emit("resolve_folder", "update", f"{source_label}，正在获取/创建目录 {resolved_dir}")
            target_cid = self.ensure_target_folder(handle, resolved_dir)
            _emit("resolve_folder", "done", f"{source_label} · 目录 {resolved_dir} (cid={target_cid})")

            current_stage = "share_snap"
            selected = [str(fid).strip() for fid in (file_ids or []) if str(fid).strip()]
            dedup_ids: List[str] = []
            seen_ids: set[str] = set()
            for fid in selected:
                if fid not in seen_ids:
                    seen_ids.add(fid)
                    dedup_ids.append(fid)

            transferred_names: List[str] = []
            if not dedup_ids:
                _emit("share_snap", "start", f"读取分享 {parsed.share_code} 的根目录文件快照")
                root_nodes = self._collect_root_nodes(
                    handle,
                    parsed.share_code,
                    parsed.receive_code,
                )
                dedup_ids = [node.file_id for node in root_nodes]
                transferred_names = _normalize_item_names([node.name for node in root_nodes])
                if not dedup_ids:
                    _emit("share_snap", "fail", "该 115 分享链接中没有可转存的文件")
                    return SingleShareTransferResult(
                        success=False,
                        share_code=parsed.share_code,
                        normalized_url=parsed.normalized_url,
                        target_dir=resolved_dir,
                        target_cid=target_cid,
                        error_code="empty_share",
                        message="该 115 分享链接中没有可转存的文件",
                    )
                _emit("share_snap", "done", f"已读取分享快照，共 {len(dedup_ids)} 个顶层条目")
            else:
                transferred_names = _normalize_item_names(file_names)
                _emit("share_snap", "skip", f"已手动勾选 {len(dedup_ids)} 个指定条目，跳过全量快照读取")

            current_stage = "share_receive"
            _emit("share_receive", "start", f"正在转存 {len(dedup_ids)} 个条目至 {resolved_dir}")
            for start in range(0, len(dedup_ids), _SHARE_RECEIVE_BATCH_SIZE):
                batch = dedup_ids[start : start + _SHARE_RECEIVE_BATCH_SIZE]
                payload = {
                    "share_code": parsed.share_code,
                    "receive_code": parsed.receive_code,
                    "file_id": ",".join(batch),
                    "cid": int(target_cid),
                    "is_check": 0,
                }
                resp = self._throttled(lambda p=payload: handle.client.share_receive(p))
                if not isinstance(resp, dict) or not resp.get("state"):
                    code, msg = classify_115_error(resp)
                    _emit("share_receive", "fail", msg)
                    return SingleShareTransferResult(
                        success=False,
                        share_code=parsed.share_code,
                        normalized_url=parsed.normalized_url,
                        target_dir=resolved_dir,
                        target_cid=target_cid,
                        selected_count=len(dedup_ids),
                        error_code=code,
                        message=msg,
                    )
            _emit("share_receive", "done", f"已成功转存 {len(dedup_ids)} 个条目至 {resolved_dir}")

            current_stage = "mp_organize"
            if should_organize:
                _emit("mp_organize", "start", f"正在提交 MoviePilot 后台媒体整理（{handle.disk_name}:{resolved_dir}）")
                organized = self._maybe_trigger_organize(
                    handle,
                    resolved_dir,
                    True,
                    item_names=transferred_names,
                )
                if organized:
                    if len(transferred_names) == 1:
                        org_detail = (
                            f"已异步提交 MoviePilot 后台媒体整理（精准定位：{transferred_names[0]}）"
                        )
                    elif transferred_names:
                        org_detail = (
                            f"已异步提交 MoviePilot 后台媒体整理（精准定位 {len(transferred_names)} 项）"
                        )
                    else:
                        org_detail = f"已异步提交 MoviePilot 后台媒体整理（目录 {resolved_dir}）"
                    _emit("mp_organize", "done", org_detail)
                else:
                    _emit("mp_organize", "done", "转存已完成；MP 整理未能立即触发（可由监控接管）")
            else:
                organized = False
                _emit("mp_organize", "skip", "未开启自动整理，交由现有 MP / P115StrmHelper 监控接管")

            return SingleShareTransferResult(
                success=True,
                share_code=parsed.share_code,
                normalized_url=parsed.normalized_url,
                target_dir=resolved_dir,
                target_cid=target_cid,
                selected_count=len(dedup_ids),
                transferred_names=transferred_names,
                message=f"已转存 {len(dedup_ids)} 个条目至 {resolved_dir}",
                organized=organized,
            )
        except P115ServiceError as exc:
            _emit(current_stage, "fail", str(exc))
            return SingleShareTransferResult(
                success=False,
                share_code=parsed.share_code,
                normalized_url=parsed.normalized_url,
                target_dir=resolved_dir,
                error_code=exc.error_code,
                message=str(exc),
            )
        except Exception as exc:
            msg = f"转存过程异常：{type(exc).__name__}"
            _emit(current_stage, "fail", msg)
            return SingleShareTransferResult(
                success=False,
                share_code=parsed.share_code,
                normalized_url=parsed.normalized_url,
                target_dir=resolved_dir,
                error_code="unexpected_error",
                message=msg,
            )

    def probe_connection(self) -> Dict[str, Any]:
        """探测 115 凭据与客户端是否可用（不暴露 Cookie 明文）。"""
        try:
            handle = self.resolve_handle()
            # 轻量检查根目录或登录态
            if hasattr(handle.client, "user_info"):
                resp = self._throttled(lambda: handle.client.user_info())
                if isinstance(resp, dict) and resp.get("state") is False:
                    code, msg = classify_115_error(resp)
                    return {
                        "ok": False,
                        "source": handle.source,
                        "source_label": SOURCE_LABELS[handle.source],
                        "error_code": code,
                        "message": msg,
                    }
            return {
                "ok": True,
                "source": handle.source,
                "source_label": SOURCE_LABELS[handle.source],
                "disk_name": handle.disk_name,
                "message": f"115 客户端就绪（{SOURCE_LABELS[handle.source]}）",
            }
        except P115ServiceError as exc:
            return {
                "ok": False,
                "source": "none",
                "source_label": SOURCE_LABELS["none"],
                "error_code": exc.error_code,
                "message": str(exc),
            }
        except Exception as exc:
            return {
                "ok": False,
                "source": "none",
                "source_label": SOURCE_LABELS["none"],
                "error_code": "probe_failed",
                "message": f"115 探测异常：{type(exc).__name__}",
            }
