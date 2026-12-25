"""测试 115 凭据复用优先级、目录树预览、整包与选文件转存及错误处理。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.plugins.re0transfer115.config import Re0TransferConfig
from app.plugins.re0transfer115.p115_service import (
    P115ServiceError,
    P115TransferService,
    classify_115_error,
)


class _Fake115Client:
    def __init__(self, label: str = "fake") -> None:
        self.label = label
        self.closed = False
        self.received_payloads: List[Dict[str, Any]] = []
        self.snap_calls: List[Dict[str, Any]] = []
        self.mkdir_calls: List[Dict[str, Any]] = []
        self.next_receive_resp: Dict[str, Any] = {"state": True}

    def close(self) -> None:
        self.closed = True

    def user_info(self) -> Dict[str, Any]:
        return {"state": True, "data": {"user_name": "tester"}}

    def fs_dir_getid(self, path: str) -> Dict[str, Any]:
        if path == "/我的接收":
            return {"state": True, "id": 100}
        return {"state": False, "id": 0}

    def fs_mkdir(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.mkdir_calls.append(payload)
        return {"state": True, "cid": 200 + len(self.mkdir_calls)}

    def share_snap(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.snap_calls.append(payload)
        return {
            "state": True,
            "data": {
                "count": 2,
                "shareinfo": {"share_title": "沙丘2 4K", "file_size": 1024 * 1024 * 500},
                "list": [
                    {"cid": "9001", "n": "正片目录", "s": 0},
                    {"fid": "9002", "cid": "0", "n": "Dune2.mkv", "s": 1024 * 1024 * 500, "sha": "ABC"},
                ],
            },
        }

    def share_receive(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.received_payloads.append(payload)
        return self.next_receive_resp


class _FakeP115DiskPlugin:
    def __init__(self, client: _Fake115Client, enabled: bool = True) -> None:
        self._client = client
        self._enabled = enabled
        self._disk_name = "115网盘Plus"
        self.folder_calls: List[Path] = []

    def get_state(self) -> bool:
        return self._enabled

    def get_folder(self, storage: str, path: Path) -> Any:
        assert storage == self._disk_name
        self.folder_calls.append(path)
        return type("FileItem", (), {"fileid": "778899", "path": path.as_posix()})()


def test_credential_reuse_priority_chain() -> None:
    runtime_client = _Fake115Client("p115disk_runtime")
    p115disk_plugin = _FakeP115DiskPlugin(runtime_client, enabled=True)
    built_cookies: List[str] = []

    def factory(cookie: str) -> _Fake115Client:
        built_cookies.append(cookie)
        return _Fake115Client(cookie)

    plugin_configs = {
        "P115Disk": {"cookie": "UID=from_disk"},
        "P115StrmHelper": {"cookies": "UID=from_strmhelper"},
    }
    cfg = Re0TransferConfig(u115_cookie="UID=from_manual", p115_request_interval=0.5)

    # 1. P115Disk 运行时优先
    svc = P115TransferService(
        cfg,
        plugin_config_getter=lambda pid: plugin_configs.get(pid, {}),
        running_plugins_getter=lambda: {"P115Disk": p115disk_plugin},
        client_factory=factory,
    )
    h1 = svc.resolve_handle()
    assert h1.source == "p115disk_runtime"
    assert h1.client is runtime_client
    assert h1.borrowed is True

    # close() 不得关闭借用自 P115Disk 的客户端
    svc.close()
    assert runtime_client.closed is False

    # 2. P115Disk 停用 -> 降级读取 P115Disk 配置 cookie
    p115disk_plugin._enabled = False
    svc.update_config(cfg)
    h2 = svc.resolve_handle()
    assert h2.source == "p115disk_config"
    assert built_cookies[-1] == "UID=from_disk"

    # 3. P115Disk 配置为空 -> 兼容读取 P115StrmHelper 的复数键 cookies
    plugin_configs["P115Disk"] = {}
    h3 = svc.resolve_handle()
    assert h3.source == "p115strmhelper_config"
    assert built_cookies[-1] == "UID=from_strmhelper"

    # 4. P115StrmHelper 也为空 -> 回退手动 u115_cookie
    plugin_configs["P115StrmHelper"] = {}
    h4 = svc.resolve_handle()
    assert h4.source == "manual_cookie"
    assert built_cookies[-1] == "UID=from_manual"

    # 5. 全无凭据 -> 报错
    svc.update_config(Re0TransferConfig(u115_cookie="", p115_request_interval=0.5))
    with pytest.raises(P115ServiceError) as exc_info:
        svc.resolve_handle()
    assert exc_info.value.error_code == "missing_credentials"


def test_preview_whole_and_selective_transfer_and_organize() -> None:
    runtime_client = _Fake115Client("runtime")
    p115disk_plugin = _FakeP115DiskPlugin(runtime_client, enabled=True)
    organized_calls: List[tuple[str, str]] = []

    cfg = Re0TransferConfig(p115_request_interval=0.5, auto_organize=False)
    svc = P115TransferService(
        cfg,
        running_plugins_getter=lambda: {"P115Disk": p115disk_plugin},
        organize_trigger=lambda disk, path: organized_calls.append((disk, path)) or True,
    )
    svc._stop_event.wait = lambda timeout=0: False  # type: ignore[method-assign]

    preview = svc.preview_share("https://115cdn.com/s/sw3demo1?password=abcd")
    assert preview.share_title == "沙丘2 4K"
    assert len(preview.items) == 2
    assert preview.items[0].is_dir is True
    assert preview.items[1].is_dir is False

    # 整包转存（默认不触发整理）
    whole_res = svc.transfer_share(
        "https://115cdn.com/s/sw3demo1?password=abcd",
        category="movie",
    )
    assert whole_res.success is True
    assert whole_res.target_cid == 778899
    assert whole_res.selected_count == 2
    assert whole_res.organized is False
    assert runtime_client.received_payloads[-1]["file_id"] == "9001,9002"
    assert len(organized_calls) == 0

    # 仅转存勾选子文件 + 显式开启转存后整理
    sel_res = svc.transfer_share(
        "https://115cdn.com/s/sw3demo1?password=abcd",
        file_ids=["9002"],
        target_dir="/我的接收/自定义",
        auto_organize=True,
    )
    assert sel_res.success is True
    assert sel_res.selected_count == 1
    assert sel_res.organized is True
    assert runtime_client.received_payloads[-1]["file_id"] == "9002"
    assert organized_calls == [("115网盘Plus", "/我的接收/自定义")]


def test_error_classification() -> None:
    assert classify_115_error({"state": False, "errno": 99, "error": "请重新登录"})[0] == "cookie_expired"
    assert classify_115_error({"state": False, "error": "访问码错误"})[0] == "invalid_receive_code"
    assert classify_115_error({"state": False, "error": "该分享已取消分享"})[0] == "share_expired"
    assert classify_115_error({"state": False, "error": "操作频繁，请稍后"})[0] == "rate_limited"


def test_preview_pagination_and_empty_subdir_count() -> None:
    class _PagedClient(_Fake115Client):
        def share_snap(self, payload: Dict[str, Any]) -> Dict[str, Any]:
            self.snap_calls.append(payload)
            cid = int(payload.get("cid") or 0)
            offset = int(payload.get("offset") or 0)
            limit = int(payload.get("limit") or 200)
            if cid == 9999:
                # 空子目录但 shareinfo.file_count 仍为全分享文件数，不应误判 has_more=True
                return {
                    "state": True,
                    "data": {
                        "count": 0,
                        "shareinfo": {"share_title": "全集", "file_count": 300, "file_size": 1024},
                        "list": [],
                    },
                }
            all_items = [
                {"fid": f"ep_{i}", "cid": str(cid), "n": f"Show.S01E{i:03d}.mkv", "s": 1000 + i}
                for i in range(1, 6)
            ]
            page = all_items[offset : offset + limit]
            return {
                "state": True,
                "data": {
                    "count": len(all_items),
                    "shareinfo": {"share_title": "全集", "file_count": 300, "file_size": 50000},
                    "list": page,
                },
            }

    client = _PagedClient()
    plugin = _FakeP115DiskPlugin(client, enabled=True)
    svc = P115TransferService(
        Re0TransferConfig(p115_request_interval=0.5),
        running_plugins_getter=lambda: {"P115Disk": plugin},
    )
    svc._stop_event.wait = lambda timeout=0: False  # type: ignore[method-assign]

    p1 = svc.preview_share("https://115cdn.com/s/sw3paged?password=abcd", cid=10, limit=2, offset=0)
    assert p1.offset == 0
    assert p1.total_count == 5
    assert p1.has_more is True
    assert [n.file_id for n in p1.items] == ["ep_1", "ep_2"]

    p2 = svc.preview_share("https://115cdn.com/s/sw3paged?password=abcd", cid=10, limit=2, offset=2)
    assert p2.offset == 2
    assert p2.has_more is True
    assert [n.file_id for n in p2.items] == ["ep_3", "ep_4"]

    p3 = svc.preview_share("https://115cdn.com/s/sw3paged?password=abcd", cid=10, limit=2, offset=4)
    assert p3.offset == 4
    assert p3.has_more is False
    assert [n.file_id for n in p3.items] == ["ep_5"]

    empty_sub = svc.preview_share("https://115cdn.com/s/sw3paged?password=abcd", cid=9999, limit=200, offset=0)
    assert empty_sub.total_count == 0
    assert empty_sub.has_more is False
    assert empty_sub.items == []

    # 跨目录多 file_id 转存去重并跳过全量快照
    snap_before = len(client.snap_calls)
    res = svc.transfer_share(
        "https://115cdn.com/s/sw3paged?password=abcd",
        file_ids=["s1_ep1", "s2_ep1", "s1_ep1"],
    )
    assert res.success is True
    assert res.selected_count == 2
    assert len(client.snap_calls) == snap_before
    assert client.received_payloads[-1]["file_id"] == "s1_ep1,s2_ep1"


def test_large_64bit_cid_precision_app_format_fallback_and_forbid_reason() -> None:
    large_cid = "2985772146878523756"
    large_fid = "2985772146878523999"

    class _FallbackClient(_Fake115Client):
        def __init__(self) -> None:
            super().__init__("fallback")
            self.app_calls: List[Dict[str, Any]] = []
            self.mode = "app_fallback"

        def share_snap(self, payload: Dict[str, Any]) -> Dict[str, Any]:
            self.snap_calls.append(payload)
            if self.mode == "forbid":
                return {
                    "state": True,
                    "data": {
                        "count": 0,
                        "shareinfo": {
                            "share_title": "违规分享",
                            "share_state": 0,
                            "forbid_reason": "该分享包含违规内容",
                        },
                        "list": [],
                    },
                }
            if self.mode == "web_zero_fid":
                return {
                    "state": True,
                    "data": {
                        "count": 1,
                        "shareinfo": {"share_title": "剧集", "share_state": 1, "file_size": 100},
                        "list": [
                            {"fid": "0", "cid": large_cid, "pid": "0", "n": "第1季", "fc": 0, "s": 0},
                        ],
                    },
                }
            # web 返回空列表，触发 share_snap_app 兜底
            return {
                "state": True,
                "data": {"count": 0, "shareinfo": {"share_title": "剧集", "share_state": 1}, "list": []},
            }

        def share_snap_app(self, payload: Dict[str, Any]) -> Dict[str, Any]:
            self.app_calls.append(payload)
            return {
                "state": True,
                "data": {
                    "count": 2,
                    "shareinfo": {"share_title": "剧集 App", "share_state": 1, "file_size": 2048},
                    "list": [
                        {"fid": large_cid, "pid": "0", "fn": "Season 1", "fc": "0", "fs": 0},
                        {"fid": large_fid, "pid": large_cid, "fn": "S01E01.mkv", "fc": "1", "fs": 2048, "sha1": "XYZ"},
                    ],
                },
            }

    client = _FallbackClient()
    plugin = _FakeP115DiskPlugin(client, enabled=True)
    svc = P115TransferService(
        Re0TransferConfig(p115_request_interval=0.5),
        running_plugins_getter=lambda: {"P115Disk": plugin},
    )
    svc._stop_event.wait = lambda timeout=0: False  # type: ignore[method-assign]

    # 1. 19 位字符串 cid 无损透传 + share_snap 返回空时回退 share_snap_app 解析 fn/fc/fs 格式
    preview = svc.preview_share("https://115cdn.com/s/sw3app?password=abcd", cid=large_cid)
    assert preview.current_cid == large_cid
    assert client.snap_calls[-1]["cid"] == int(large_cid)
    assert len(client.app_calls) == 1
    assert len(preview.items) == 2
    assert preview.items[0].is_dir is True
    assert preview.items[0].file_id == large_cid
    assert preview.items[0].cid == large_cid
    assert preview.items[1].is_dir is False
    assert preview.items[1].file_id == large_fid
    assert preview.items[1].size == 2048

    # 2. Web 格式中 fid="0" 的目录项不被误判为文件
    client.mode = "web_zero_fid"
    web_prev = svc.preview_share("https://115cdn.com/s/sw3app?password=abcd", cid="0")
    assert web_prev.current_cid == "0"
    assert len(web_prev.items) == 1
    assert web_prev.items[0].is_dir is True
    assert web_prev.items[0].cid == large_cid

    # 3. shareinfo.forbid_reason 非空时直接抛出明确异常，而非静默空列表
    client.mode = "forbid"
    with pytest.raises(P115ServiceError) as exc_info:
        svc.preview_share("https://115cdn.com/s/sw3app?password=abcd", cid="0")
    assert "违规" in str(exc_info.value)
