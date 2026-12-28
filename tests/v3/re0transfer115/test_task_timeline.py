"""测试异步串行任务队列、实时时间轴步骤回调、失败重试与历史步骤持久化。"""

from __future__ import annotations

import time
from typing import Any, List

from app.plugins.re0transfer115 import Re0Transfer115
from app.plugins.re0transfer115.re0_client import Re0Error, Re0UnlockOutcome
from app.plugins.re0transfer115.schemas import (
    ClearHistoryRequest,
    Re0TransferRequest,
    ShareTransferRequest,
    SingleShareTransferResult,
)
from app.plugins.re0transfer115.task_manager import TaskTimelineTracker, TransferTaskManager


def test_task_manager_runs_strictly_serially_and_records_duration() -> None:
    mgr = TransferTaskManager()
    events: List[str] = []

    def make_runner(label: str):
        def _run(tracker: TaskTimelineTracker) -> None:
            tracker.start_step("s1", f"{label} start")
            events.append(f"{label}:start")
            time.sleep(0.04)
            events.append(f"{label}:end")
            tracker.complete_step("s1", f"{label} done")

        return _run

    t1 = mgr.submit(
        task_type="re0_transfer",
        title="任务1",
        steps=[("s1", "步骤1")],
        runner=make_runner("A"),
    )
    t2 = mgr.submit(
        task_type="re0_transfer",
        title="任务2",
        steps=[("s1", "步骤1")],
        runner=make_runner("B"),
    )

    assert mgr.wait_idle(timeout=3.0) is True
    # 严格串行：A 完整结束后才开始 B
    assert events == ["A:start", "A:end", "B:start", "B:end"]

    s1 = mgr.get_task(t1.task_id)
    s2 = mgr.get_task(t2.task_id)
    assert s1 is not None and s1.status == "success"
    assert s2 is not None and s2.status == "success"
    assert s1.total_duration_ms is not None and s1.total_duration_ms >= 30
    assert s1.steps[0].started_at != ""
    assert s1.steps[0].finished_at != ""
    mgr.stop()


def test_re0_async_transfer_timeline_confirmation_failure_retry_and_history() -> None:
    plugin = Re0Transfer115()
    plugin.init_plugin({"enabled": True, "re0_cookie": "token=ok", "u115_cookie": "UID=ok"})
    plugin.api_clear_history(ClearHistoryRequest(clear_history=True, clear_dedup=True))

    # 1. 付费未确认不得入队
    unconfirmed = plugin.api_re0_transfer_async(
        Re0TransferRequest(
            slug="paid_slug_1",
            title="沙丘 4K",
            media_type="movie",
            tmdb_id="438631",
            unlock_points=10,
            confirm_paid=False,
        )
    )
    assert unconfirmed.success is True
    assert unconfirmed.data is not None
    assert unconfirmed.data.requires_confirmation is True
    assert unconfirmed.data.task_id == ""

    # 2. 首次解锁模拟失败 -> 验证时间轴标红并支持重试
    attempt = {"n": 0}

    def fake_unlock(_slug: str, *, on_progress: Any = None) -> Re0UnlockOutcome:
        attempt["n"] += 1
        if on_progress:
            on_progress("fetch_resource", "start", "请求资源页")
            on_progress("fetch_resource", "done", "未解锁，进入浏览器")
            on_progress("browser_unlock", "start", "启动浏览器")
        if attempt["n"] == 1:
            if on_progress:
                on_progress("browser_unlock", "fail", "模拟超时")
            raise Re0Error("模拟超时")
        if on_progress:
            on_progress("browser_unlock", "update", "点击确认解锁")
            on_progress("browser_unlock", "done", "拿到 115 链接")
        return Re0UnlockOutcome(
            share_url="https://115cdn.com/s/sw3retryok?password=abcd",
            already_owned=False,
            receive_code="abcd",
        )

    def fake_transfer(_url: str, *, on_progress: Any = None, **_kwargs: Any) -> SingleShareTransferResult:
        if on_progress:
            on_progress("resolve_folder", "start", "定位目录")
            on_progress("resolve_folder", "done", "cid=123")
            on_progress("share_snap", "start", "读快照")
            on_progress("share_snap", "done", "共 2 项")
            on_progress("share_receive", "start", "开始转存")
            on_progress("share_receive", "done", "转存完成")
            on_progress("mp_organize", "skip", "未开启自动整理")
        return SingleShareTransferResult(
            success=True,
            share_code="sw3retryok",
            normalized_url="https://115cdn.com/s/sw3retryok?password=abcd",
            target_dir="/我的接收/Re0转存",
            target_cid=123,
            selected_count=2,
            message="已转存 2 个条目",
        )

    assert plugin._re0_client is not None
    assert plugin._p115_service is not None
    plugin._re0_client.unlock_resource = fake_unlock  # type: ignore[method-assign]
    plugin._p115_service.transfer_share = fake_transfer  # type: ignore[method-assign]

    submitted = plugin.api_re0_transfer_async(
        Re0TransferRequest(
            slug="paid_slug_1",
            title="沙丘 4K",
            media_type="movie",
            tmdb_id="438631",
            unlock_points=10,
            confirm_paid=True,
        )
    )
    assert submitted.success is True
    assert submitted.data is not None
    first_id = submitted.data.task_id
    assert plugin._ensure_task_manager().wait_idle(timeout=3.0) is True

    failed_state = plugin.api_get_task(first_id).data
    assert failed_state is not None
    assert failed_state.status == "failed"
    assert failed_state.can_retry is True
    step_map = {s.key: s for s in failed_state.steps}
    assert step_map["validate"].status == "success"
    assert step_map["fetch_resource"].status == "success"
    assert step_map["browser_unlock"].status == "failed"
    assert "模拟超时" in step_map["browser_unlock"].detail

    # 3. 触发重试 -> 成功完成全部 7 步并持久化到历史记录
    retry_resp = plugin.api_retry_task(first_id)
    assert retry_resp.success is True
    assert retry_resp.data is not None
    retry_id = retry_resp.data.task_id
    assert retry_id != first_id
    assert plugin._ensure_task_manager().wait_idle(timeout=3.0) is True

    ok_state = plugin.api_get_task(retry_id).data
    assert ok_state is not None
    assert ok_state.status == "success"
    ok_steps = {s.key: s for s in ok_state.steps}
    assert ok_steps["browser_unlock"].status == "success"
    assert ok_steps["share_receive"].status == "success"
    assert ok_steps["mp_organize"].status == "skipped"

    # 历史记录包含完整步骤以供回看
    hist = plugin.api_get_history(limit=10).data
    assert hist is not None and hist.total == 2
    assert hist.items[0].task_id == retry_id
    assert len(hist.items[0].steps) == 7
    assert hist.items[0].steps[5].key == "share_receive"
    assert hist.items[0].steps[5].status == "success"

    plugin.stop_service()


def test_share_async_single_and_batch_timeline() -> None:
    plugin = Re0Transfer115()
    plugin.init_plugin({"enabled": True, "u115_cookie": "UID=ok"})
    plugin.api_clear_history(ClearHistoryRequest(clear_history=True, clear_dedup=True))

    def fake_transfer(url: str, *, on_progress: Any = None, **_kwargs: Any) -> SingleShareTransferResult:
        if on_progress:
            on_progress("resolve_folder", "start", "定位目录")
            on_progress("resolve_folder", "done", "cid=456")
            on_progress("share_snap", "skip", "已勾选指定文件")
            on_progress("share_receive", "start", "转存勾选文件")
            on_progress("share_receive", "done", "转存 1 项成功")
            on_progress("mp_organize", "skip", "未开启自动整理")
        code = url.split("/s/")[1].split("?")[0]
        return SingleShareTransferResult(
            success=True,
            share_code=code,
            normalized_url=url,
            target_dir="/我的接收/Re0转存",
            target_cid=456,
            selected_count=1,
            message="转存成功",
        )

    assert plugin._p115_service is not None
    plugin._p115_service.transfer_share = fake_transfer  # type: ignore[method-assign]
    plugin._p115_service.resolve_handle = lambda: object()  # type: ignore[method-assign]
    plugin._p115_service.ensure_target_folder = lambda _h, _d: 456  # type: ignore[method-assign]

    # 单条选文件
    r1 = plugin.api_transfer_share_async(
        ShareTransferRequest(
            url="https://115cdn.com/s/sw3single1?password=abcd",
            file_ids=["9002"],
        )
    )
    assert r1.success is True and r1.data is not None
    assert plugin._ensure_task_manager().wait_idle(timeout=3.0) is True
    s1 = plugin.api_get_task(r1.data.task_id).data
    assert s1 is not None and s1.status == "success"
    assert [s.key for s in s1.steps] == [
        "parse_links",
        "resolve_folder",
        "share_snap",
        "share_receive",
        "mp_organize",
    ]

    # 多条批量
    r2 = plugin.api_transfer_share_async(
        ShareTransferRequest(
            text=(
                "资源1 https://115cdn.com/s/sw3batch1?password=aaaa\n"
                "资源2 https://115.com/s/sw3batch2 提取码：bbbb"
            )
        )
    )
    assert r2.success is True and r2.data is not None
    assert plugin._ensure_task_manager().wait_idle(timeout=3.0) is True
    s2 = plugin.api_get_task(r2.data.task_id).data
    assert s2 is not None and s2.status == "success"
    assert len(s2.share_results) == 2
    assert [s.key for s in s2.steps] == [
        "parse_links",
        "resolve_folder",
        "transfer_batch",
        "mp_organize",
    ]

    plugin.stop_service()


def test_timeline_mp_organize_does_not_block_serial_queue(monkeypatch: Any) -> None:
    """回归测试：开启自动整理后，时间轴 mp_organize 毫秒级完成且不阻塞后续串行转存任务。"""
    import sys
    import types

    plugin = Re0Transfer115()
    plugin.init_plugin({"enabled": True, "u115_cookie": "UID=ok", "auto_organize": True})
    plugin.api_clear_history(ClearHistoryRequest(clear_history=True, clear_dedup=True))

    do_transfer_calls: List[str] = []

    class _SlowFileItem:
        def __init__(self, path: str, name: str, item_type: str = "dir") -> None:
            self.storage = "115网盘Plus"
            self.path = path
            self.name = name
            self.type = item_type

    root_item = _SlowFileItem("/我的接收/Re0转存/", "Re0转存", "dir")
    child_a = _SlowFileItem("/我的接收/Re0转存/电影A/", "电影A", "dir")
    child_b = _SlowFileItem("/我的接收/Re0转存/电影B/", "电影B", "dir")

    class _StubStorageChain:
        def get_file_item(self, storage: str, path: Any) -> Any:
            return root_item

        def list_files(self, fileitem: Any, recursion: bool = False) -> List[Any]:
            return [child_a, child_b]

    class _SlowTransferChain:
        def do_transfer(self, fileitem: Any, **_kwargs: Any) -> tuple[bool, str]:
            time.sleep(0.3)
            do_transfer_calls.append(fileitem.path)
            return True, ""

    fake_chain_pkg = sys.modules.get("app.chain") or types.ModuleType("app.chain")
    fake_chain_pkg.__path__ = []  # type: ignore[attr-defined]
    fake_storage_mod = types.ModuleType("app.chain.storage")
    fake_transfer_mod = types.ModuleType("app.chain.transfer")
    fake_storage_mod.StorageChain = _StubStorageChain  # type: ignore[attr-defined]
    fake_transfer_mod.TransferChain = _SlowTransferChain  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.chain", fake_chain_pkg)
    monkeypatch.setitem(sys.modules, "app.chain.storage", fake_storage_mod)
    monkeypatch.setitem(sys.modules, "app.chain.transfer", fake_transfer_mod)

    class _FastClient:
        def fs_dir_getid(self, _path: str) -> dict[str, Any]:
            return {"state": True, "id": 100}

        def share_snap(self, payload: dict[str, Any]) -> dict[str, Any]:
            name = "电影A" if payload["share_code"] == "sw3fast1" else "电影B"
            return {
                "state": True,
                "data": {"count": 1, "list": [{"cid": "111", "n": name, "s": 0}]},
            }

        def share_receive(self, _payload: dict[str, Any]) -> dict[str, Any]:
            return {"state": True}

    assert plugin._p115_service is not None
    plugin._p115_service._client_factory = lambda _c: _FastClient()
    plugin._p115_service._stop_event.wait = lambda timeout=0: False  # type: ignore[method-assign]

    t_start = time.monotonic()
    r1 = plugin.api_transfer_share_async(
        ShareTransferRequest(url="https://115cdn.com/s/sw3fast1?password=aaaa", auto_organize=True)
    )
    r2 = plugin.api_transfer_share_async(
        ShareTransferRequest(url="https://115cdn.com/s/sw3fast2?password=bbbb", auto_organize=True)
    )
    assert r1.success and r1.data and r2.success and r2.data
    assert plugin._ensure_task_manager().wait_idle(timeout=3.0) is True
    queue_elapsed = time.monotonic() - t_start

    # 两条串行转存任务应在后台两次 0.3s do_transfer（共 0.6s）之前全部完成
    assert queue_elapsed < 0.25
    st1 = plugin.api_get_task(r1.data.task_id).data
    st2 = plugin.api_get_task(r2.data.task_id).data
    assert st1 is not None and st1.status == "success" and st1.organized is True
    assert st2 is not None and st2.status == "success" and st2.organized is True
    org_step_1 = next(s for s in st1.steps if s.key == "mp_organize")
    org_step_2 = next(s for s in st2.steps if s.key == "mp_organize")
    assert org_step_1.duration_ms is not None and org_step_1.duration_ms < 150
    assert org_step_2.duration_ms is not None and org_step_2.duration_ms < 150

    # 等待后台整理线程跑完，验证两个新增目录均真正触发了 do_transfer
    assert plugin._p115_service.wait_organize_idle(timeout=3.0) is True
    assert do_transfer_calls == ["/我的接收/Re0转存/电影A/", "/我的接收/Re0转存/电影B/"]

    plugin.stop_service()
