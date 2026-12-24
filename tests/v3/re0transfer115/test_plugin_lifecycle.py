"""测试 Re0Transfer115 插件生命周期、V3 API 响应契约、付费二次确认与虚拟分身隔离。"""

from __future__ import annotations

from typing import Any, Dict
import sys
import types

from app.sdk import scheduler as scheduler_sdk
from app.plugins.re0transfer115 import Re0Transfer115
from app.plugins.re0transfer115.re0_client import Re0UnlockOutcome
from app.plugins.re0transfer115.schemas import (
    ClearHistoryRequest,
    Re0MediaItem,
    Re0ResourceItem,
    Re0TransferRequest,
    ShareLinkParseRequest,
    SingleShareTransferResult,
)


def test_v3_contracts_render_mode_sidebar_and_api_declarations() -> None:
    plugin = Re0Transfer115()
    plugin.init_plugin({"enabled": True, "sidebar_nav_enabled": True})

    assert plugin.get_render_mode() == ("vue", "dist/assets")
    form_schema, form_defaults = plugin.get_form()
    assert form_schema is None
    assert form_defaults["auto_max_points"] == 0
    assert form_defaults["reuse_p115disk"] is True
    assert form_defaults["reuse_p115strmhelper"] is True
    assert form_defaults["default_target_dir"] == "/我的接收/Re0转存"
    assert "movie_target_dir" not in form_defaults
    assert "tv_target_dir" not in form_defaults
    assert "anime_target_dir" not in form_defaults
    assert "custom_target_dirs" not in form_defaults
    assert plugin.get_page() is None

    # 兼容旧配置中的多余目录字段（安全忽略，不报错）
    plugin.init_plugin(
        {
            "enabled": True,
            "sidebar_nav_enabled": True,
            "default_target_dir": "/临时",
            "movie_target_dir": "/旧电影目录",
            "tv_target_dir": "/旧剧集目录",
        }
    )
    status = plugin.api_get_status()
    assert status.data is not None
    assert status.data.default_target_dir == "/临时"
    assert len(status.data.preset_dirs) == 1
    assert status.data.preset_dirs[0].path == "/临时"

    nav = plugin.get_sidebar_nav()
    assert len(nav) == 1
    assert nav[0]["nav_key"] == "main"

    apis = plugin.get_api()
    assert len(apis) >= 10
    for route in apis:
        assert route.get("auth") == "bear"
        assert route.get("response_model") is not None

    # 关闭侧栏或停用插件后，侧栏入口消失
    plugin.init_plugin({"enabled": True, "sidebar_nav_enabled": False})
    assert plugin.get_sidebar_nav() == []
    plugin.stop_service()


def test_paid_re0_transfer_requires_explicit_confirmation() -> None:
    plugin = Re0Transfer115()
    plugin.init_plugin({"enabled": True, "re0_cookie": "token=ok", "u115_cookie": "UID=ok"})

    unlock_called = False

    def fake_unlock(_slug: str) -> Re0UnlockOutcome:
        nonlocal unlock_called
        unlock_called = True
        return Re0UnlockOutcome(
            share_url="https://115cdn.com/s/sw3paidok?password=abcd",
            already_owned=False,
            receive_code="abcd",
        )

    def fake_transfer(_url: str, **_kwargs: Any) -> SingleShareTransferResult:
        return SingleShareTransferResult(
            success=True,
            share_code="sw3paidok",
            normalized_url="https://115cdn.com/s/sw3paidok?password=abcd",
            target_dir="/我的接收/Re0转存",
            target_cid=999,
            selected_count=1,
            message="已转存",
        )

    assert plugin._re0_client is not None
    assert plugin._p115_service is not None
    plugin._re0_client.unlock_resource = fake_unlock  # type: ignore[method-assign]
    plugin._p115_service.transfer_share = fake_transfer  # type: ignore[method-assign]

    # 未确认时绝不调用 unlock_resource
    unconfirmed = plugin.api_re0_transfer(
        Re0TransferRequest(
            slug="paid115slug02",
            title="沙丘2 原盘",
            media_type="movie",
            tmdb_id="693134",
            unlock_points=20,
            confirm_paid=False,
        )
    )
    assert unconfirmed.success is True
    assert unconfirmed.data is not None
    assert unconfirmed.data.requires_confirmation is True
    assert unconfirmed.data.status == "confirmation_required"
    assert unlock_called is False

    # 二次确认后才真正执行解锁并转存
    confirmed = plugin.api_re0_transfer(
        Re0TransferRequest(
            slug="paid115slug02",
            title="沙丘2 原盘",
            media_type="movie",
            tmdb_id="693134",
            unlock_points=20,
            confirm_paid=True,
        )
    )
    assert confirmed.success is True
    assert confirmed.data is not None
    assert confirmed.data.status == "transferred"
    assert unlock_called is True

    # 验证历史与清理接口
    history_resp = plugin.api_get_history(limit=10)
    assert history_resp.data is not None
    assert history_resp.data.total >= 1

    clear_resp = plugin.api_clear_history(ClearHistoryRequest(clear_history=True, clear_dedup=True))
    assert clear_resp.success is True
    assert clear_resp.data is not None
    assert clear_resp.data.cleared_history is True
    assert clear_resp.data.cleared_dedup is True


def test_onlyonce_schedule_and_virtual_clone_isolation() -> None:
    plugin_a = Re0Transfer115()
    plugin_a.init_plugin({"enabled": True, "onlyonce": True, "auto_subscribe_enabled": True})
    assert ("Re0Transfer115", "subscribe_sync_once") in scheduler_sdk._once_jobs

    # 停止后应清除待执行的一次性任务
    plugin_a.stop_service()
    assert ("Re0Transfer115", "subscribe_sync_once") not in scheduler_sdk._once_jobs

    # 虚拟分身隔离测试：不同运行类名的数据与服务 ID 互不串台
    CloneClass = type("Re0Transfer115_Clone", (Re0Transfer115,), {})
    plugin_b = CloneClass()
    plugin_a.init_plugin({"enabled": True, "auto_subscribe_enabled": True})
    plugin_b.init_plugin({"enabled": True, "auto_subscribe_enabled": True})

    svc_a = plugin_a.get_service()
    svc_b = plugin_b.get_service()
    assert svc_a[0]["id"] == "Re0Transfer115.SubscribeSync"
    assert svc_b[0]["id"] == "Re0Transfer115_Clone.SubscribeSync"

    plugin_a.api_clear_history(ClearHistoryRequest(clear_history=True, clear_dedup=True))
    plugin_b.api_clear_history(ClearHistoryRequest(clear_history=True, clear_dedup=True))
    plugin_a._record_transfer(source="share_link", title="仅属于 A")
    assert plugin_a.api_get_history().data.total == 1  # type: ignore[union-attr]
    assert plugin_b.api_get_history().data.total == 0  # type: ignore[union-attr]

    # API 链接解析空结果仍返回 success=True
    parse_resp = plugin_a.api_parse_share_links(ShareLinkParseRequest(text="无链接纯文本"))
    assert parse_resp.success is True
    assert parse_resp.data is not None
    assert parse_resp.data.items == []


def test_direct_tmdb_enrichment_and_resources_media_backfill(monkeypatch: Any) -> None:
    # 模拟 MoviePilot 宿主配置（自定义 TMDB 图片域名 + 开启全局图片缓存）
    fake_cfg_mod = types.ModuleType("app.sdk.config")
    fake_cfg_mod.settings = types.SimpleNamespace(  # type: ignore[attr-defined]
        TMDB_IMAGE_DOMAIN="img.mp-mirror.test",
        GLOBAL_IMAGE_CACHE=True,
    )
    monkeypatch.setitem(sys.modules, "app.sdk.config", fake_cfg_mod)

    # 模拟 MoviePilot MediaChain().recognize_media 返回完整元数据
    fake_chain_pkg = types.ModuleType("app.chain")
    fake_chain_pkg.__path__ = []  # type: ignore[attr-defined]
    fake_media_mod = types.ModuleType("app.chain.media")

    class _FakeMediaInfo:
        title = "沙丘"
        original_title = "Dune"
        year = "2021"
        poster_path = "https://image.tmdb.org/t/p/w500/dune-poster.jpg"
        overview = "在遥远的未来，厄崔迪家族奉命掌管香料星球。"

    class _FakeMediaChain:
        def recognize_media(self, **_kwargs: Any) -> _FakeMediaInfo:
            return _FakeMediaInfo()

    fake_media_mod.MediaChain = _FakeMediaChain  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.chain", fake_chain_pkg)
    monkeypatch.setitem(sys.modules, "app.chain.media", fake_media_mod)

    plugin = Re0Transfer115()
    plugin.init_plugin({"enabled": True, "re0_cookie": "token=ok"})

    search_resp = plugin.api_re0_search(query="movie:438631", search_type="multi")
    assert search_resp.success is True
    assert search_resp.data is not None
    assert search_resp.data.prefer_image_proxy is True
    assert len(search_resp.data.items) == 1
    item = search_resp.data.items[0]
    assert item.title == "沙丘"
    assert item.original_title == "Dune"
    assert item.year == "2021"
    assert item.poster == "https://img.mp-mirror.test/t/p/w500/dune-poster.jpg"
    assert "香料星球" in item.overview

    assert plugin._re0_client is not None
    plugin._re0_client.get_resources_with_media = lambda _mtype, _tid: (  # type: ignore[method-assign]
        [
            Re0ResourceItem(
                slug="slug-cover-test",
                href="/resource/115/slug-cover-test",
                title="沙丘 4K Remux",
            )
        ],
        Re0MediaItem(
            tmdb_id="438631",
            media_type="movie",
            title="沙丘",
            original_title="Dune",
            year="2021",
            poster="https://image.tmdb.org/t/p/w342/from-detail.jpg",
            overview="详情页简介回填",
        ),
    )

    res_resp = plugin.api_re0_resources(media_type="movie", tmdb_id="438631")
    assert res_resp.success is True
    assert res_resp.data is not None
    assert res_resp.data.prefer_image_proxy is True
    assert res_resp.data.media is not None
    assert res_resp.data.media.poster == "https://img.mp-mirror.test/t/p/w342/from-detail.jpg"
    assert res_resp.data.media.overview == "详情页简介回填"
    assert len(res_resp.data.resources) == 1
    plugin.stop_service()
